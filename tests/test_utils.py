# -*- coding: utf-8 -*-

'''
Tests for basic capturing
'''

import json
import os
import tempfile
import unittest

from pyca import utils, config, db
from tests.tools import CurlMock, reload
from tests.tools import ShouldFailException as ShouldFail


class TestPycaUtils(unittest.TestCase):

    def setUp(self):
        config.config()['services']['org.opencastproject.capture.agent'] = \
            ['http://oc/capture-agent']
        config.config()['agent']['name'] = 'my agent'
        config.config()['ui']['url'] = 'http://pyca.example.org:5000'
        # Do not depend on the inputs of a local configuration file
        config.config()['agent']['inputs'] = []

        # db
        self.fd, self.dbfile = tempfile.mkstemp()
        config.config()['agent']['database'] = 'sqlite:///' + self.dbfile
        db.init()

    def tearDown(self):
        os.close(self.fd)
        os.remove(self.dbfile)
        reload(utils)
        reload(config)

    def test_get_service(self):
        res = '''{"services":{
                    "service":{
                        "type":"org.opencastproject.capture.admin",
                        "host":"https://octestallinone.virtuos.uos.de",
                        "path":"/capture-admin",
                        "active":true,
                        "online":true,
                        "maintenance":false,
                        "jobproducer":false,
                        "onlinefrom":"2016-11-20T02:01:03.525+01:00",
                        "service_state":"NORMAL",
                        "state_changed":"2016-11-20T02:01:03.525+01:00",
                        "error_state_trigger":0,
                        "warning_state_trigger":0}}}'''.encode('utf-8')
        # Mock http_request method
        utils.http_request = lambda x, y=False, timeout=0: res
        endpoint = u'https://octestallinone.virtuos.uos.de/capture-admin'
        self.assertEqual(utils.get_service(''), [endpoint])

    def test_ensurelist(self):
        self.assertEqual(utils.ensurelist(1), [1])
        self.assertEqual(utils.ensurelist([1]), [1])

    def test_service(self):
        utils.terminate(False)
        utils.get_service = lambda x: 'x'
        self.assertEqual(utils.service('x'), 'x')

    def test_agent_configuration(self):
        cfg = utils.agent_configuration()
        self.assertEqual(cfg['opencast.agent.version'], '2')
        for key in ('vendor.name', 'vendor.model', 'vendor.hardware',
                    'vendor.firmware'):
            self.assertTrue(1 <= len(cfg[key]) <= 256, key)
        self.assertEqual(cfg['capture.local.capable'], 'true')
        self.assertEqual(cfg['capture.local.canstartpaused'], 'false')
        self.assertEqual(cfg['capture.stream.capable'], 'false')
        self.assertEqual(cfg['address'], 'http://pyca.example.org:5000')
        # Opencast rejects empty lists
        self.assertFalse(any(k.startswith('capture.device') for k in cfg))
        # Must be serializable as JSON
        json.dumps(cfg)

    def test_agent_configuration_inputs(self):
        config.config()['agent']['inputs'] = ['presenter/source',
                                              'presentation/source']
        cfg = utils.agent_configuration()
        self.assertEqual(cfg['capture.device.names'],
                         ['presenter/source', 'presentation/source'])

    def test_agent_configuration_vendor_override(self):
        config.config()['agent']['vendor_name'] = 'ACME'
        config.config()['agent']['vendor_model'] = 'Recorder'
        config.config()['agent']['vendor_hardware'] = 'rev B'
        config.config()['agent']['vendor_firmware'] = '1.2.3'
        cfg = utils.agent_configuration()
        self.assertEqual(cfg['vendor.name'], 'ACME')
        self.assertEqual(cfg['vendor.model'], 'Recorder')
        self.assertEqual(cfg['vendor.hardware'], 'rev B')
        self.assertEqual(cfg['vendor.firmware'], '1.2.3')

    def test_http_request(self):
        config.config()['server']['insecure'] = True
        config.config()['server']['certificate'] = 'nowhere'
        with self.assertRaises(Exception) as e:
            utils.http_request('http://127.0.0.1:8', [('x', 'y')])
        self.assertEqual(e.exception.args[0], 7)

    def test_http_request_mocked_curl(self):
        config.config()['server']['insecure'] = True
        config.config()['server']['certificate'] = 'nowhere'
        utils.pycurl.Curl = CurlMock
        try:
            utils.http_request('http://127.0.0.1:8', [('x', 'y')])
        except Exception:
            self.fail()
        reload(utils.pycurl)

    def test_http_json_request_mocked_curl(self):
        options = []

        class Curl(CurlMock):
            def setopt(self, *args):
                options.append(args)

        utils.pycurl.Curl = Curl
        try:
            code, body = utils.http_json_request(
                'http://127.0.0.1:8', {'state': 'idle'}, method='PUT')
        finally:
            reload(utils.pycurl)
        self.assertEqual((code, body), (200, b''))
        options = dict(options)
        self.assertEqual(json.loads(options[CurlMock.POSTFIELDS]),
                         {'state': 'idle'})
        self.assertEqual(options[CurlMock.CUSTOMREQUEST], 'PUT')
        self.assertIn('Content-Type: application/json',
                      options[CurlMock.HTTPHEADER])
        # Error codes carry meaning and must not raise
        self.assertNotIn(CurlMock.FAILONERROR, options)

    def opencast(self, **responses):
        '''Fake the CA API 2.x endpoints of Opencast.

        Responses are given per request as `<method>_<endpoint>`, e.g.
        `post_register=(409, b'')` or `post_state=(404, b'')`. Unspecified
        requests succeed. The agent configuration Opencast reports contains
        version 2.

        :return: List of (method, path, data) of all requests
        '''
        requests = []
        base = 'http://oc/capture-agent'

        def request(url, data=None, method=None, timeout=None):
            method = method or ('POST' if data is not None else 'GET')
            path = url[len(base):]
            requests.append((method, path, data))
            # /register/<name> or the last segment, e.g. /agent/<name>/state
            segment = path.split('/')[1] if path.startswith('/register/') \
                else path.rsplit('/', 1)[-1]
            response = responses.get(f'{method}_{segment}'.lower())
            if isinstance(response, Exception):
                raise response
            if response:
                return response
            if method == 'GET' and path.endswith('/configuration'):
                return 200, b'{"opencast.agent.version": "2"}'
            return 200, b''

        utils.http_json_request = request
        return requests

    def test_register_ca_new_agent(self):
        requests = self.opencast()
        with self.assertLogs('pyca.utils', 'INFO') as logs:
            utils.register_ca('capturing')
        self.assertEqual([(m, p) for m, p, _ in requests], [
            ('POST', '/register/my%20agent'),
            ('GET', '/agent/my%20agent/configuration'),
            ('POST', '/agent/my%20agent/state')])
        self.assertEqual(requests[0][2], utils.agent_configuration())
        self.assertEqual(requests[2][2], {'state': 'capturing'})
        self.assertTrue(any('registered this agent as CA API 2.x' in m
                            for m in logs.output))
        self.assertFalse(any('WARNING' in m for m in logs.output))

        # Later updates only send the state
        del requests[:]
        utils.register_ca('idle')
        self.assertEqual(requests, [
            ('POST', '/agent/my%20agent/state', {'state': 'idle'})])

    def test_register_ca_known_agent(self):
        # Opencast knows the agent from an earlier start
        requests = self.opencast(post_register=(409, b''))
        utils.register_ca()
        self.assertEqual([(m, p) for m, p, _ in requests], [
            ('POST', '/register/my%20agent'),
            ('PUT', '/agent/my%20agent/configuration'),
            ('GET', '/agent/my%20agent/configuration'),
            ('POST', '/agent/my%20agent/state')])
        self.assertEqual(requests[1][2], utils.agent_configuration())

    def test_register_ca_rejected(self):
        requests = self.opencast(post_register=(400, b'Invalid'))
        with self.assertLogs('pyca.utils', 'ERROR') as logs:
            utils.register_ca()
        self.assertTrue(any('Invalid' in m for m in logs.output))
        # No state for an agent Opencast does not accept, but try again
        self.assertEqual([p for _, p, _ in requests], ['/register/my%20agent'])
        utils.register_ca()
        self.assertEqual(len(requests), 2)

    def test_register_ca_unknown_agent(self):
        # E.g. if the agent was removed in Opencast. Register again.
        requests = self.opencast(post_state=(404, b'Unknown agent'))
        with self.assertLogs('pyca.utils', 'WARNING'):
            utils.register_ca()
        del requests[:]
        utils.register_ca()
        self.assertEqual(requests[0][1], '/register/my%20agent')

    def test_register_ca_state_unchanged(self):
        requests = self.opencast(post_state=(304, b''))
        utils.register_ca()
        del requests[:]
        utils.register_ca()
        self.assertEqual([p for _, p, _ in requests],
                         ['/agent/my%20agent/state'])

    def test_register_ca_connection_error(self):
        requests = self.opencast(post_register=ShouldFail(None, 0))
        with self.assertLogs('pyca.utils', 'WARNING'):
            utils.register_ca()
        self.assertEqual(len(requests), 1)
        self.assertFalse(utils._registered)

    def test_register_ca_backup_mode(self):
        requests = self.opencast()
        config.config()['agent']['backup_mode'] = True
        utils.register_ca()
        self.assertEqual(requests, [])

    def test_register_ca_missing_endpoint(self):
        requests = self.opencast()
        utils.service = lambda name, force_update=False: []
        with self.assertLogs('pyca.utils', 'WARNING') as logs:
            utils.register_ca()
        self.assertTrue(any('CA API 2.x' in m for m in logs.output))
        self.assertEqual(requests, [])

    def test_register_ca_registered_as_1x(self):
        self.opencast(get_configuration=(
            200, b'{"opencast.agent.version": "1"}'))
        with self.assertLogs('pyca.utils', 'WARNING') as logs:
            utils.register_ca()
        self.assertTrue(any('did not register' in m for m in logs.output))

    def test_register_ca_version_unknown(self):
        # Unusable answers must not raise
        for response in ((200, b'not json'), (200, b'[]'), (500, b''),
                         ShouldFail(None, 0)):
            utils._registered = False
            self.opencast(get_configuration=response)
            utils.register_ca()
            self.assertTrue(utils._registered)

    def test_ingest_endpoints(self):
        self.opencast(get_endpoints=(200, json.dumps({
            'org.opencastproject.ingest': ['http://a/ingest',
                                           'http://b/ingest']}).encode()))
        self.assertEqual(utils.ingest_endpoints(),
                         ['http://a/ingest', 'http://b/ingest'])

    def test_ingest_endpoints_override(self):
        requests = self.opencast()
        overrides = config.config()['server']['service_overrides']
        overrides['org.opencastproject.ingest'] = 'http://proxy/ingest'
        self.addCleanup(overrides.pop, 'org.opencastproject.ingest')
        self.assertEqual(utils.ingest_endpoints(), ['http://proxy/ingest'])
        self.assertEqual(requests, [])

    def test_ingest_endpoints_unavailable(self):
        for response in ((200, b'{}'), (200, b'not json'), (500, b''),
                         (200, b'{"org.opencastproject.ingest": []}')):
            self.opencast(get_endpoints=response)
            with self.assertRaises(RuntimeError):
                utils.ingest_endpoints()

    def test_recording_state(self):
        requests = self.opencast()
        utils.recording_state('123', 'capturing')
        self.assertEqual(requests, [
            ('POST', '/recording/123/state', {'state': 'capturing'})])

        # Errors are logged, but do not raise
        for response in ((400, b'State is invalid'), ShouldFail(None, 0)):
            self.opencast(post_state=response)
            with self.assertLogs('pyca.utils', 'WARNING'):
                utils.recording_state('123', 'capturing')

        requests = self.opencast()
        config.config()['agent']['backup_mode'] = True
        utils.recording_state('123', 'capturing')
        self.assertEqual(requests, [])

    def test_set_service_status_immediate(self):
        self.opencast()
        utils.set_service_status_immediate(db.Service.SCHEDULE,
                                           db.ServiceStatus.IDLE)
        utils.set_service_status_immediate(db.Service.INGEST,
                                           db.ServiceStatus.BUSY)
        utils.set_service_status_immediate(db.Service.CAPTURE,
                                           db.ServiceStatus.BUSY)
