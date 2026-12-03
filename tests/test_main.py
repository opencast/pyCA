# -*- coding: utf-8 -*-
'''
pyCA tests for schedule handling
'''

import multiprocessing
import os
import signal
import sys
import tempfile
import unittest

from pyca import __main__, agentstate, capture, ingest, schedule, ui, utils
from pyca import config as pyca_config
from tests.tools import should_fail, ShouldFailException, reload


class TestPycaMain(unittest.TestCase):

    def setUp(self):
        # Disable `print`
        # Ugly but compatible with Python 2
        sys.stdout = ShouldFailException()
        sys.stdout.write = lambda x: ''
        sys.stdout.flush = lambda: ''

    def teardown(self):
        reload(sys)

    def test_help(self):
        # test scenarios which end in the usage being printed
        sys.argv = ['pyca', '-h']
        try:
            __main__.main()
        except BaseException as e:
            self.assertEqual(e.code, 0)
        sys.argv = ['pyca', '-x']
        try:
            __main__.main()
        except BaseException as e:
            self.assertEqual(e.code, 1)
        sys.argv = ['pyca', 'too', 'many', 'arguments']
        try:
            __main__.main()
        except BaseException as e:
            self.assertEqual(e.code, 2)
        sys.argv = ['pyca', 'fail']
        try:
            __main__.main()
        except BaseException as e:
            self.assertEqual(e.code, 3)

    def test_broken_configuration_type(self):
        configs = ('[capture]\nflavors = "x/source"\nfiles = a, b',
                   '[agent]\nupdate_frequency = "nan"')
        for config in configs:
            fd, fn = tempfile.mkstemp()
            with open(fn, 'w') as f:
                f.write(config)
            sys.argv = ['pyca', '-c', fn, 'fail']
            try:
                __main__.main()
            except BaseException as e:
                self.assertEqual(e.code, 4)
            os.close(fd)
            os.remove(fn)

    def test_run(self):
        for mod in (agentstate, capture, ingest, schedule):
            mod.run = should_fail
            sys.argv = ['pyca', mod.__name__.split('.')[-1]]
            with self.assertRaises(ShouldFailException):
                __main__.main()

        # Test ui start
        ui.app.run = should_fail
        sys.argv = ['pyca', 'ui']
        with self.assertRaises(ShouldFailException):
            __main__.main()

        # Test run all
        for mod in (agentstate, capture, ingest, schedule):
            mod.run = lambda: True
        sys.argv = ['pyca', 'run']
        try:
            __main__.main()
        except Exception:
            self.fail()

        for mod in (agentstate, capture, ingest, schedule):
            reload(mod)

    def test_run_services_inherit_state(self):
        # The services run in their own processes. They must use the
        # configuration passed on the command line and the signal handlers
        # of the main process.
        fd, fn = tempfile.mkstemp()
        with open(fn, 'w') as f:
            f.write("[agent]\nname = 'from-command-line'\n"
                    "[logging]\nstderr = False\n")
        results = multiprocessing.get_context('fork').SimpleQueue()
        modules = (agentstate, capture, ingest, schedule)

        def report():
            handler = signal.getsignal(signal.SIGINT)
            results.put((pyca_config.config('agent', 'name'),
                         handler is __main__.sigint_handler))

        try:
            for mod in modules:
                mod.run = report
            sys.argv = ['pyca', '-c', fn, 'run']
            __main__.main()
            for _ in modules:
                self.assertEqual(results.get(), ('from-command-line', True))
        finally:
            os.close(fd)
            os.remove(fn)
            for mod in modules:
                reload(mod)
            # Restore the default configuration for other tests
            pyca_config.update_configuration()

    def test_sigterm(self):
        with self.assertRaises(BaseException) as e:
            __main__.sigterm_handler(0, 0)
        self.assertEqual(e.exception.code, 0)
        self.assertTrue(utils.terminate())
