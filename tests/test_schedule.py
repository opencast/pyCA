# -*- coding: utf-8 -*-
'''
pyCA tests for schedule handling
'''

import json
import os
import os.path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from pyca import schedule, config, db, utils
from tests.tools import should_fail, terminate_fn, reload


def calendar_entry(uid, start, end, agent='pyca', **properties):
    '''A calendar entry like Opencast sends it when asked for timestamps'''
    agent_config = {'event.title': 'TEST ' + uid,
                    'org.opencastproject.workflow.definition': 'fast'}
    agent_config.update(properties)
    return {
        'data': {
            'agentConfig': agent_config,
            'agentId': agent,
            'eventId': uid,
            'startDate': start * 1000,
            'endDate': end * 1000,
            'presenters': [],
            'recording': {},
            'workflowProperties': {},
        },
        'episode-dublincore': '<dublincore>' + uid + '</dublincore>',
    }


class TestPycaSchedule(unittest.TestCase):

    def setUp(self):
        utils.http_request = lambda x, y=False, timeout=0: b'xxx'
        utils.http_json_request = lambda *args, **kwargs: (200, b'{}')
        self.fd, self.dbfile = tempfile.mkstemp()
        config.config()['agent']['database'] = 'sqlite:///' + self.dbfile
        config.config()['agent']['name'] = 'pyca'
        config.config()['services']['org.opencastproject.capture.agent'] = \
            ['http://oc/capture-agent']
        db.init()

        now = int(time.time())
        self.calendar = [
            calendar_entry('upcoming', now + 60, now + 3600),
            calendar_entry('finished', now - 3600, now - 60),
        ]

    def tearDown(self):
        os.close(self.fd)
        os.remove(self.dbfile)
        reload(utils)
        reload(schedule)

    def respond(self, calendar):
        '''Let Opencast answer with the given calendar and record the URLs
        requested'''
        requests = []

        def request(url, post_data=None, timeout=None):
            requests.append(url)
            return json.dumps(calendar).encode('utf-8')

        schedule.http_request = request
        return requests

    def upcoming(self):
        return db.get_session().query(db.UpcomingEvent).all()

    def test_get_schedule_failures(self):
        # Failed request
        schedule.http_request = should_fail
        schedule.get_schedule()
        self.assertEqual(self.upcoming(), [])

        # Unparsable calendar
        schedule.http_request = lambda x: b'<not json>'
        schedule.get_schedule()
        self.assertEqual(self.upcoming(), [])

    def test_get_schedule(self):
        requests = self.respond(self.calendar)
        schedule.get_schedule()

        url = urlparse(requests[0])
        self.assertEqual(url.path, '/capture-agent/calendar')
        query = parse_qs(url.query)
        self.assertEqual(query['agentId'], ['pyca'])
        self.assertEqual(query['timestamp'], ['true'])
        self.assertIn('cutoff', query)

        # Events which already ended are not stored
        events = self.upcoming()
        self.assertEqual([event.uid for event in events], ['upcoming'])
        event = events[0]
        self.assertEqual(event.title, 'TEST upcoming')
        self.assertEqual(event.end - event.start, 3600 - 60)

    def test_parse_calendar(self):
        entry = calendar_entry('x', 1000, 2000, **{
            'capture.device.names': 'presenter/source'})
        event, = schedule.parse_calendar([entry], 'pyca')
        self.assertEqual(event['uid'], 'x')
        self.assertEqual(event['dtstart'], 1000)
        self.assertEqual(event['dtend'], 2000)
        self.assertEqual(event['summary'], 'TEST x')

        # The attachments look like the ones of the CA API 1.x iCalendar,
        # which ingest and the user interface rely on
        properties, episode = event['attach']
        self.assertEqual(properties['x-apple-filename'], schedule.PROPERTIES)
        lines = properties['data'].split('\n')
        self.assertIn('capture.device.names=presenter/source', lines)
        self.assertIn('org.opencastproject.workflow.definition=fast', lines)
        self.assertEqual(episode['x-apple-filename'], 'episode.xml')
        self.assertEqual(episode['fmttype'], 'application/xml')
        self.assertEqual(episode['data'], '<dublincore>x</dublincore>')

    def test_parse_calendar_other_agent(self):
        # Never record events of other agents, even if Opencast sends them
        entry = calendar_entry('x', 1000, 2000, agent='someone else')
        with self.assertLogs('pyca.schedule', 'WARNING'):
            self.assertEqual(schedule.parse_calendar([entry], 'pyca'), [])

    def test_local_capture_disabled(self):
        now = int(time.time())
        self.respond([
            calendar_entry('enabled', now + 60, now + 120,
                           **{'capture.local.enable': 'true',
                              'capture.local.autostart': 'false'}),
            calendar_entry('disabled', now + 60, now + 120,
                           **{'capture.local.enable': 'false'})])
        with self.assertLogs('pyca.schedule', 'INFO') as logs:
            schedule.get_schedule()
        self.assertEqual([event.uid for event in self.upcoming()],
                         ['enabled'])
        self.assertTrue(any('disabled' in m for m in logs.output))

        # Logged only once
        with patch.object(schedule.logger, 'info') as info:
            schedule.get_schedule()
        info.assert_not_called()
        self.assertEqual([event.uid for event in self.upcoming()],
                         ['enabled'])

    def test_run(self):
        self.respond(self.calendar)
        schedule.terminate = terminate_fn(2)
        schedule.run()
