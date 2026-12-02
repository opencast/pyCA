# -*- coding: utf-8 -*-
'''
Browser tests for the pyCA web interface.

The tests start the pyCA web interface on a random local port, using a
temporary configuration and a copy of the test database, and drive it with
Playwright. Most tests replace the JSON API with mocked responses to put the
interface into specific states. The integration tests at the end talk to the
real backend.

Run with:

    python -m unittest discover -s ui-tests

Environment variables:

    PYCA_TEST_BROWSER   chromium (default), firefox or webkit
    PYCA_TEST_HEADED    set to 1 to show the browser window
'''

import gzip
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import WSGIRequestHandler, make_server

from pyca import config

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DB = os.path.join(BASE_DIR, '.github', 'test.db.gz')
USERNAME = 'admin'
PASSWORD = 'opencast'

# A 1x1 transparent PNG
PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
    '0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')


class QuietRequestHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


server = None
tmpdir = None
playwright = None
browser = None


def setUpModule():
    global server, tmpdir, playwright, browser
    tmpdir = tempfile.mkdtemp()
    database = os.path.join(tmpdir, 'pyca.db')
    with gzip.open(TEST_DB) as src, open(database, 'wb') as dst:
        shutil.copyfileobj(src, dst)
    cfgfile = os.path.join(tmpdir, 'pyca.conf')
    with open(cfgfile, 'w') as f:
        f.write(f'''
[agent]
name = 'pyca-test'
database = 'sqlite:///{database}'
[capture]
directory = '{tmpdir}'
[ui]
username = '{USERNAME}'
password = '{PASSWORD}'
refresh_rate = 10
[logging]
stderr = False
''')
    config.update_configuration(cfgfile)

    # Import the app only after the configuration is set
    from pyca.ui import app
    server = make_server('127.0.0.1', 0, app, threaded=True,
                         request_handler=QuietRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    playwright = sync_playwright().start()
    browser_type = getattr(playwright,
                           os.environ.get('PYCA_TEST_BROWSER', 'chromium'))
    browser = browser_type.launch(
        headless=os.environ.get('PYCA_TEST_HEADED') != '1')
    expect.set_options(timeout=5000)


def tearDownModule():
    browser.close()
    playwright.stop()
    server.shutdown()
    shutil.rmtree(tmpdir)


def base_url():
    return f'http://127.0.0.1:{server.server_port}'


def new_context(**kwargs):
    '''Browser context with fixed locale and time zone so that dates render
    predictably.
    '''
    options = {
        'base_url': base_url(),
        'http_credentials': {'username': USERNAME, 'password': PASSWORD},
        'locale': 'en-GB',
        'timezone_id': 'UTC',
    }
    options.update(kwargs)
    return browser.new_context(**options)


def event(uid, start, status, title=None):
    return {
        'type': 'event',
        'id': uid,
        'attributes': {
            'uid': uid,
            'start': start,
            'end': start + 3600,
            'title': title or f'Event {uid}',
            'status': status,
            'data': {},
        }}


# 2021-10-01 15:00:00 UTC
T0 = 1633100400
GIB = 1024 ** 3


class MockApi():
    '''Mocked JSON API. Change the attributes to change the responses.
    '''

    def __init__(self):
        self.name = 'test-agent'
        self.services = {'agentstate': 'idle', 'capture': 'idle',
                         'ingest': 'idle', 'schedule': 'idle'}
        self.events = []
        self.previews = []
        self.metrics = {
            'disk_usage_in_bytes': {
                'total': 4 * GIB, 'used': 1 * GIB, 'free': 3 * GIB},
            'load': {'1m': 0.5, '5m': 0.25, '15m': 0.125},
            'memory_usage_in_bytes': {
                'total': 8 * GIB, 'available': 6 * GIB, 'used': 2 * GIB,
                'free': 4 * GIB, 'buffers': GIB // 2, 'cached': GIB // 2},
            'services': [{'name': 'capture', 'status': 'idle'},
                         {'name': 'ingest', 'status': 'busy'}],
            'upstream': {'last_synchronized': '2021-10-01T14:07:43.701193'},
        }
        self.logs = None
        self.schedule_status = 200

    def install(self, page):
        page.route('**/api/**', self.handle)
        page.route('**/img/*', lambda route: route.fulfill(
            body=PNG, content_type='image/png'))

    def json(self, route, content, status=200):
        route.fulfill(status=status, body=json.dumps(content),
                      content_type='application/vnd.api+json')

    def handle(self, route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        if path == '/api/name':
            return self.json(route, {'meta': {'name': self.name}})
        if path == '/api/services':
            return self.json(route, {'meta': {'services': self.services}})
        if path == '/api/events':
            return self.json(route, {'data': self.events})
        if path.startswith('/api/events/') and method == 'PATCH':
            return self.json(route, {'data': []})
        if path == '/api/previews':
            return self.json(route, {'data': [
                {'attributes': {'id': i}, 'id': str(i), 'type': 'preview'}
                for i in range(len(self.previews))]})
        if path == '/api/metrics':
            return self.json(route, {'meta': self.metrics})
        if path == '/api/logs':
            if self.logs is None:
                return self.json(route, {'errors': [{
                    'status': 404, 'title': 'Logs are disabled.'}]}, 404)
            return self.json(route, {'data': [{
                'id': '1', 'type': 'logs',
                'attributes': {'lines': self.logs}}]})
        if path == '/api/schedule' and method == 'POST':
            if self.schedule_status != 200:
                return self.json(route, {'errors': []}, self.schedule_status)
            return self.json(route, {'data': ['Event scheduled']})
        route.fulfill(status=500, body=f'Unexpected request {method} {path}')


class UiTestCase(unittest.TestCase):

    def setUp(self):
        self.context = new_context()
        self.page = self.context.new_page()
        self.api = MockApi()
        self.api.install(self.page)

    def tearDown(self):
        self.context.close()

    def load(self, refresh=60):
        self.page.goto(f'/static/index.html?refresh={refresh}')
        # Wait until the first data has arrived
        expect(self.page.locator('h1')).to_contain_text(self.api.name)

    def summary(self, label):
        '''Value of a box in the status summary at the top'''
        return self.page.locator('#status > div') \
            .filter(has_text=label).locator('div').nth(1)

    def rows(self):
        '''Event rows of the recordings table'''
        return self.page.locator('#recordings tbody tr:not(.extendlist)')

    def section(self, heading):
        return self.page.locator('section').filter(
            has=self.page.get_by_role('heading', name=heading))

    def metric(self, name):
        return self.section('Status').locator('tr') \
            .filter(has_text=name).locator('td').nth(1)


class TestHeader(UiTestCase):

    def test_title(self):
        self.load()
        expect(self.page.locator('header')).to_have_text('pyCA')
        expect(self.page).to_have_title('pyCA')

    def test_agent_name(self):
        self.load()
        expect(self.page.locator('h1')).to_have_text(
            'Capture Agent “test-agent”')

    def test_idle(self):
        self.load()
        expect(self.summary('Capture')).to_have_text('Idle')
        expect(self.summary('Upload')).to_have_text('Idle')

    def test_busy(self):
        self.api.services['capture'] = 'busy'
        self.api.services['ingest'] = 'busy'
        self.load()
        expect(self.summary('Capture')).to_have_text('Recording')
        expect(self.summary('Upload')).to_have_text('Uploading')

    def test_processed_count(self):
        self.api.events = [
            event('a', T0 + 7200, 'upcoming'),
            event('b', T0, 'finished uploading'),
            event('c', T0 - 7200, 'failed recording')]
        self.load()
        expect(self.summary('Processed')).to_have_text('2')

    def test_upcoming_count(self):
        self.api.events = [
            event('a', T0 + 7200, 'upcoming'),
            event('b', T0 + 3600, 'upcoming'),
            event('c', T0, 'finished uploading')]
        self.load()
        expect(self.summary('Upcoming')).to_have_text('2')


class TestRecordings(UiTestCase):

    def test_empty(self):
        self.load()
        expect(self.rows()).to_have_count(0)

    def test_content(self):
        self.api.events = [
            event('a', T0 + 86400, 'upcoming', 'Upcoming event'),
            event('b', T0, 'finished uploading', 'Recorded event')]
        self.load()
        expect(self.rows()).to_have_count(2)
        expect(self.rows().nth(0).locator('td')).to_have_text([
            'Upcoming event', '02/10/2021, 15:00:00', '02/10/2021, 16:00:00',
            'upcoming'])
        expect(self.rows().nth(1).locator('td')).to_have_text([
            'Recorded event', '01/10/2021, 15:00:00', '01/10/2021, 16:00:00',
            'finished uploading'])

    def test_full_title_on_hover(self):
        title = 'A very long title ' * 10
        self.api.events = [event('a', T0, 'upcoming', title)]
        self.load()
        expect(self.rows().first.locator('td').first) \
            .to_have_attribute('title', title)

    def test_title_is_not_html(self):
        title = '<b>Not bold</b>'
        self.api.events = [event('a', T0, 'upcoming', title)]
        self.load()
        expect(self.rows().first.locator('td').first).to_have_text(title)
        expect(self.page.locator('#recordings b')).to_have_count(0)

    def test_event_in_processing_listed_once(self):
        # An event that is being recorded is still in the list of upcoming
        # events, but should only be listed once.
        self.api.events = [
            event('a', T0, 'upcoming'),
            event('a', T0, 'recording')]
        self.load()
        expect(self.rows()).to_have_count(1)
        expect(self.rows().first.locator('td').nth(3)) \
            .to_have_text('recording')

    def test_more_upcoming(self):
        self.api.events = [event(f'u{i}', T0 + i * 3600, 'upcoming')
                           for i in range(7)]
        self.load()
        expect(self.rows()).to_have_count(5)
        self.page.get_by_text('more upcoming events…').click()
        expect(self.rows()).to_have_count(7)
        expect(self.page.get_by_text('more upcoming events…')) \
            .to_have_count(0)

    def test_more_recorded(self):
        self.api.events = [event(f'r{i}', T0 - i * 3600, 'finished uploading')
                           for i in range(17)]
        self.load()
        expect(self.rows()).to_have_count(15)
        self.page.get_by_text('more recorded events…').click()
        expect(self.rows()).to_have_count(17)
        expect(self.page.get_by_text('more recorded events…')) \
            .to_have_count(0)

    def test_more_spans_table(self):
        self.api.events = [event(f'u{i}', T0 + i * 3600, 'upcoming')
                           for i in range(7)]
        self.load()
        expect(self.page.locator('#recordings .extendlist td')) \
            .to_have_attribute('colspan', '4')

    def test_error_icon(self):
        self.api.events = [
            event('a', T0, 'failed recording'),
            event('b', T0 - 3600, 'partial recording'),
            event('c', T0 - 7200, 'finished uploading')]
        self.load()
        expect(self.rows()).to_have_count(3)
        expect(self.rows().nth(0).locator('.warning svg')).to_have_count(1)
        expect(self.rows().nth(1).locator('.warning svg')).to_have_count(1)
        expect(self.rows().nth(2).locator('.warning')).to_have_count(0)

    def test_retry_button(self):
        self.api.events = [
            event('a', T0, 'failed uploading'),
            event('b', T0 - 3600, 'paused after recording'),
            event('c', T0 - 7200, 'finished uploading'),
            event('d', T0 - 9000, 'failed recording')]
        self.load()
        expect(self.rows()).to_have_count(4)
        retry = self.page.get_by_title('Retry upload')
        expect(retry).to_have_count(2)
        expect(self.rows().nth(0).get_by_title('Retry upload')) \
            .to_have_count(1)
        expect(self.rows().nth(1).get_by_title('Retry upload')) \
            .to_have_count(1)

    def test_retry_upload(self):
        self.api.events = [event('a', T0, 'failed uploading')]
        # Hold back the response to check the state while the request is
        # in progress
        held = []
        self.page.route('**/api/events/a', lambda route: held.append(route))
        self.load()
        status = self.rows().first.locator('td').nth(3)
        self.page.get_by_title('Retry upload').click()
        expect(status).to_have_text('action pending')
        expect(self.rows().first.locator('svg.spin')).to_have_count(1)

        self.assertEqual(len(held), 1)
        request = held[0].request
        self.assertEqual(request.method, 'PATCH')
        self.assertEqual(request.post_data_json, {'data': [{
            'attributes': {'status': 'finished recording'},
            'id': 'a',
            'type': 'event'}]})
        held[0].fulfill(status=200, body='{"data": []}',
                        content_type='application/vnd.api+json')
        expect(status).to_have_text('finished recording')


class TestPreview(UiTestCase):

    def test_no_preview(self):
        self.load()
        expect(self.page.get_by_text('No preview image')).to_be_visible()
        expect(self.section('Preview Images').locator('img')) \
            .to_have_count(0)

    def test_previews(self):
        self.api.previews = ['a', 'b']
        self.load()
        images = self.section('Preview Images').locator('img')
        expect(images).to_have_count(2)
        expect(images.nth(0)) \
            .to_have_attribute('src', re.compile(r'^/img/0\?'))
        expect(images.nth(1)) \
            .to_have_attribute('src', re.compile(r'^/img/1\?'))
        expect(self.page.get_by_text('No preview image')).to_be_hidden()


class TestStatus(UiTestCase):

    def test_groups(self):
        self.load()
        expect(self.section('Status').locator('th')) \
            .to_have_text(['Machine', 'Services', 'Upstream'])

    def test_machine(self):
        self.load()
        expect(self.metric('Load Averages')).to_have_text('0.5 0.25 0.125')
        expect(self.metric('Disk Usage')).to_have_text('25% (3 GB free)')
        expect(self.metric('Memory Usage')) \
            .to_have_text('25% (4 GB free, 1 GB buffers/cached)')

    def test_services(self):
        self.load()
        expect(self.metric('Capture')).to_have_text('idle')
        expect(self.metric('Ingest')).to_have_text('busy')

    def test_last_schedule_update(self):
        self.load()
        expect(self.metric('Last Schedule Update')).to_contain_text('2021')

    def test_never_updated(self):
        self.api.metrics['upstream']['last_synchronized'] = None
        self.load()
        expect(self.metric('Last Schedule Update')).to_have_text('never')


class TestLogs(UiTestCase):

    def test_disabled(self):
        self.load()
        expect(self.section('Status').locator('th').first).to_be_visible()
        expect(self.page.get_by_role('heading', name='Logs')) \
            .to_have_count(0)

    def test_logs(self):
        self.api.logs = ['first line', '<b>second line</b>']
        self.load()
        logs = self.section('Logs')
        expect(logs).to_contain_text('first line')
        expect(logs).to_contain_text('<b>second line</b>')
        expect(logs.locator('b')).to_have_count(0)
        # One line per log line
        lines = logs.locator('pre').evaluate('''e => {
            const range = document.createRange();
            range.selectNodeContents(e);
            const tops = [...range.getClientRects()]
                .map(rect => Math.round(rect.top));
            return new Set(tops).size;
        }''')
        self.assertEqual(lines, 2)


class TestSchedule(UiTestCase):

    def test_defaults(self):
        self.load()
        expect(self.page.get_by_label('Title')).to_have_value('pyCA Recording')
        expect(self.page.get_by_label('Creator')) \
            .to_have_value('Administrator')
        expect(self.page.get_by_label('Duration (min)')).to_have_value('5')

    def test_schedule(self):
        self.load()
        self.page.get_by_label('Title').fill('My recording')
        self.page.get_by_label('Creator').fill('Somebody')
        self.page.get_by_label('Duration (min)').fill('10')
        with self.page.expect_request('**/api/schedule') as request:
            self.page.get_by_role('button', name='Start').click()
        self.assertEqual(request.value.method, 'POST')
        self.assertEqual(request.value.post_data_json, {'data': [{
            'title': 'My recording',
            'creator': 'Somebody',
            'duration': 600}]})
        # The form is available again afterwards
        expect(self.page.get_by_role('button', name='Start')).to_be_visible()

    def test_required_fields(self):
        self.load()
        self.page.get_by_label('Title').fill('')
        requests = []
        self.page.on('request', lambda r: requests.append(r.url))
        self.page.get_by_role('button', name='Start').click()
        self.page.wait_for_timeout(500)
        self.assertFalse([r for r in requests if '/api/schedule' in r])

    def test_conflict(self):
        self.api.schedule_status = 409
        self.load()
        with self.page.expect_event('dialog') as dialog:
            self.page.get_by_role('button', name='Start').click()
        self.assertIn('Conflict', dialog.value.message)


class TestRefresh(UiTestCase):

    def test_refresh(self):
        self.load(refresh=1)
        self.api.name = 'renamed-agent'
        self.api.events = [event('a', T0, 'upcoming', 'New event')]
        expect(self.page.locator('h1')).to_contain_text('renamed-agent')
        expect(self.rows()).to_have_count(1)


class TestIntegration(unittest.TestCase):
    '''Tests against the real backend using the test database.
    '''

    def setUp(self):
        self.context = new_context()
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()

    def test_authentication_required(self):
        context = new_context(http_credentials=None)
        try:
            response = context.new_page().goto('/')
            self.assertEqual(response.status, 401)
        finally:
            context.close()

    def test_redirect_with_refresh_rate(self):
        self.page.goto('/')
        expect(self.page).to_have_url(re.compile(
            r'/static/index\.html\?refresh=10$'))

    def test_page(self):
        self.page.goto('/')
        expect(self.page.locator('h1')).to_have_text(
            'Capture Agent “pyca-test”')
        rows = self.page.locator('#recordings tbody tr:not(.extendlist)')
        expect(rows.locator('td:nth-child(4)')).to_have_text([
            'upcoming', 'failed uploading', 'failed recording',
            'finished uploading'])
        expect(rows.first.locator('td').first) \
            .to_have_text(re.compile('^Lorem Ipsum'))
        expect(self.page.locator('#status')).to_contain_text('Processed')
        expect(self.page.locator('section').filter(has_text='Agentstate')
               .locator('tr').filter(has_text='Agentstate')) \
            .to_contain_text('stopped')

    def test_retry_upload(self):
        self.page.goto('/static/index.html?refresh=1')
        row = self.page.locator('#recordings tbody tr') \
            .filter(has_text='failed uploading')
        expect(row).to_have_count(1)
        uid = '07122657-2611-4f2b-9c28-aaf9ec4930f9'
        try:
            row.get_by_title('Retry upload').click()
            status = self.page.locator('#recordings tbody tr td:nth-child(4)')
            expect(status).to_contain_text(['finished recording'])
        finally:
            # Restore the test database for other tests
            self.context.request.patch(
                f'/api/events/{uid}',
                headers={'Content-Type': 'application/vnd.api+json'},
                data=json.dumps({'data': [{
                    'attributes': {'status': 'failed uploading'},
                    'id': uid,
                    'type': 'event'}]}))


if __name__ == '__main__':
    unittest.main()
