# -*- coding: utf-8 -*-
'''
pyCA tests for schedule handling
'''

import os
import os.path
import subprocess
import sys
import tempfile
import unittest

from prometheus_client import CollectorRegistry
from pyca import ui, config, db
from pyca.ui.recordings_collector import RecordingsCollector
from unittest import mock


class TestPycaUI(unittest.TestCase):

    auth = {'Authorization': 'Basic YWRtaW46b3BlbmNhc3Q='}

    def setUp(self):
        self.fd1, self.dbfile = tempfile.mkstemp()
        self.fd2, self.previewfile = tempfile.mkstemp()
        config.config()['capture']['preview'] = [self.previewfile]
        config.config()['agent']['database'] = 'sqlite:///' + self.dbfile
        db.init()

    def tearDown(self):
        os.close(self.fd1)
        os.close(self.fd2)
        os.remove(self.dbfile)
        os.remove(self.previewfile)

    def test_home(self):
        # Without authentication
        with ui.app.test_request_context():
            self.assertEqual(ui.home().status_code, 401)

        # With authentication
        with ui.app.test_request_context(headers=self.auth):
            self.assertEqual(ui.home().status_code, 302)

    def test_prometheus_metrics(self):
        # Without authentication
        with ui.app.test_request_context():
            self.assertEqual(ui.prometheus_metrics().status_code, 401)

        # With authentication
        with ui.app.test_request_context(headers=self.auth):
            r = ui.prometheus_metrics()
            self.assertEqual(r.status_code, 200)
            data = r.data.decode()
            self.assertIn('pyca_service_state_info', data)
            self.assertIn('pyca_events_count', data)
            self.assertIn('ingest', data)
            self.assertIn('upcoming', data)
            r.close()

    def test_import_does_not_use_database(self):
        # Needs a new interpreter since the modules are already loaded here
        code = 'import pyca.ui, pyca.db; print(hasattr(pyca.db, "engine"))'
        out = subprocess.check_output([sys.executable, '-c', code])
        self.assertEqual(out.decode().split()[-1], 'False')

    def test_metrics_use_current_database(self):
        registry = CollectorRegistry(auto_describe=True)
        with mock.patch('pyca.db.get_session') as get_session:
            RecordingsCollector(registry=registry)
            get_session.assert_not_called()

        self.assertEqual(self.recorded_events(registry), 0)

        # Switch to another database after the collector was created
        fd, dbfile = tempfile.mkstemp()
        try:
            config.config()['agent']['database'] = 'sqlite:///' + dbfile
            db.init()
            session = db.get_session()
            event = db.RecordedEvent()
            event.uid = '123'
            event.start = 1
            event.end = 2
            event.title = 'test'
            event.data = b'{}'
            event.status = db.Status.FINISHED_RECORDING
            session.add(event)
            session.commit()
            session.close()
            self.assertEqual(self.recorded_events(registry), 1)
        finally:
            os.close(fd)
            os.remove(dbfile)

    def recorded_events(self, registry):
        return sum(
            sample.value for metric in registry.collect()
            for sample in metric.samples
            if sample.labels['type'] != 'upcoming')

    def test_ui(self):
        # Without authentication
        with ui.app.test_request_context():
            self.assertEqual(ui.serve_image(0).status_code, 401)

        # With authentication
        with ui.app.test_request_context(headers=self.auth):
            self.assertEqual(ui.serve_image(9)[1], 404)
        with ui.app.test_request_context(headers=self.auth):
            r = ui.serve_image(0)
            self.assertEqual(r.status_code, 200)
            r.close()
