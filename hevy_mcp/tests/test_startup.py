"""Stage codes must reach HA stderr even when dependencies/logging cannot start."""
import asyncio
import builtins
from contextlib import ExitStack
import io
import os
import socket
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch
import run
from tests.test_addon import TOKEN, HOST


class StartupTests(TestCase):
    def fixture(self, stack):
        mocks = {}
        for target, value in {
            'settings.load_settings': (TOKEN, {'HEVY_API_KEY': 'synthetic-api-key'}, 'info'),
            'security.require_internal_network': HOST,
            'app.build_app': (Mock(), Mock()),
        }.items():
            mocks[target] = stack.enter_context(patch(target, return_value=value))
        mocks['logs'] = stack.enter_context(patch('addon_logs.AddonLogs'))
        original_socket = socket.socket
        listener = Mock()
        def make_socket(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0, fileno=None):
            if family == socket.AF_INET and fileno is None:
                return listener
            return original_socket(family, type, proto, fileno=fileno)
        mocks['socket'] = stack.enter_context(patch('socket.socket', side_effect=make_socket))
        mocks['socket'].return_value = listener
        # Avoid persistent logger/process state changes during unit tests.
        stack.enter_context(patch('addon_logs.quiet_frameworks'))
        stack.enter_context(patch('os.umask'))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        mocks['serve'] = stack.enter_context(patch('run.serve_application', new_callable=AsyncMock))
        mocks['stderr'] = stack.enter_context(patch('sys.stderr', new_callable=io.StringIO))
        return mocks

    def test_every_failure_stage_reaches_console_without_exception_values(self):
        for stage, failing in [('logs','logs'), ('options','settings.load_settings'),
                ('network','security.require_internal_network'), ('application','app.build_app'),
                ('http','serve')]:
            with self.subTest(stage=stage), ExitStack() as stack:
                m = self.fixture(stack)
                m[failing].side_effect = RuntimeError('PRIVATE-SECRET\nTraceback: private data')
                self.assertEqual(run.main(), 1)
                self.assertEqual(m['stderr'].getvalue(), f'HEVY_MCP stage={stage} code=failed\n')
                self.assertNotIn('PRIVATE', str(m['logs'].mock_calls))
                if stage != 'http':
                    m['serve'].assert_not_called()
                self.assertNotIn('ready', m['stderr'].getvalue())

    def test_import_error_and_system_exit_are_redacted(self):
        original = builtins.__import__
        def unavailable(name, *args, **kwargs):
            if name == 'app':
                raise ImportError('PRIVATE-SECRET')
            return original(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=unavailable), \
             patch('os.umask'), patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.assertEqual(run.main(), 1)
            self.assertEqual(stderr.getvalue(), 'HEVY_MCP stage=imports code=failed\n')
        with ExitStack() as stack:
            m = self.fixture(stack)
            m['serve'].side_effect = SystemExit('PRIVATE-SECRET')
            self.assertEqual(run.main(), 1)
            self.assertEqual(m['stderr'].getvalue(), 'HEVY_MCP stage=http code=failed\n')

    def test_bind_failure_never_reports_ready(self):
        with ExitStack() as stack:
            m = self.fixture(stack)
            m['socket'].return_value.bind.side_effect = OSError('PRIVATE-SECRET')
            self.assertEqual(run.main(), 1)
            self.assertEqual(m['stderr'].getvalue(), 'HEVY_MCP stage=http code=failed\n')
            m['serve'].assert_not_called()
            m['socket'].return_value.close.assert_called_once()

    def test_normal_shutdown_cleans_up_and_replaces_inherited_mock_mode(self):
        with ExitStack() as stack:
            m = self.fixture(stack)
            os.environ.update(HEVY_MOCK='1', HEVY_MOCK_FILE='private-path', HEVY_API_KEY='stale')
            self.assertEqual(run.main(), 0)
            self.assertNotIn('HEVY_MOCK', os.environ)
            self.assertNotIn('HEVY_MOCK_FILE', os.environ)
            self.assertEqual(os.environ['HEVY_API_KEY'], 'synthetic-api-key')
            self.assertEqual(m['stderr'].getvalue(), 'HEVY_MCP stage=http code=stopped\n')
            m['logs'].return_value.close.assert_called_once()
            m['socket'].return_value.bind.assert_called_once_with(('0.0.0.0',8765))

    def test_cleanup_failure_is_reported_before_exit(self):
        for resource, stage in [('socket','http'),('logs','logs')]:
            with ExitStack() as stack:
                m = self.fixture(stack)
                m[resource].return_value.close.side_effect = RuntimeError('PRIVATE-SECRET')
                self.assertEqual(run.main(), 1)
                self.assertEqual(m['stderr'].getvalue(), f'HEVY_MCP stage={stage} code=failed\n')

    def test_ready_only_after_uvicorn_has_bound_and_completed_lifespan(self):
        import uvicorn
        state = []
        async def startup(server, sockets=None):
            self.assertEqual(state, [])
            self.assertNotIn('ready', stderr.getvalue())
            state.append('bound')
            server.started = True
        async def serve(server, sockets=None):
            self.assertFalse(server.config.proxy_headers)
            self.assertFalse(server.config.access_log)
            self.assertEqual(server.config.ws, 'none')
            self.assertEqual(server.config.workers, 1)
            self.assertEqual(server.config.port, 8765)
            await server.startup(sockets)
        with patch.object(uvicorn.Server, 'startup', startup), \
             patch.object(uvicorn.Server, 'serve', serve), \
             patch('sys.stderr', new_callable=io.StringIO) as stderr:
            asyncio.run(run.serve_application(Mock(), Mock(), Mock()))
            self.assertEqual(state, ['bound'])
            self.assertEqual(stderr.getvalue(), 'HEVY_MCP stage=http code=ready\n')

    def test_lifespan_failure_no_ready_and_server_options(self):
        import uvicorn
        async def failed(server, sockets=None):
            server.started = False
        with patch.object(uvicorn.Server, 'serve', failed), \
             patch('sys.stderr', new_callable=io.StringIO) as stderr:
            with self.assertRaises(RuntimeError):
                asyncio.run(run.serve_application(Mock(), Mock(), Mock()))
            self.assertEqual(stderr.getvalue(), '')

    def test_production_framework_silencing_excludes_payloads_from_console(self):
        import logging
        from addon_logs import quiet_frameworks
        names = ('', 'mcp', 'uvicorn', 'uvicorn.error', 'uvicorn.access', 'httpx2', 'httpcore2')
        saved = [(logging.getLogger(name), logging.getLogger(name).handlers[:],
                  logging.getLogger(name).level, logging.getLogger(name).propagate) for name in names]
        try:
            with patch('sys.stderr', new_callable=io.StringIO) as stderr, \
                 patch('sys.stdout', new_callable=io.StringIO) as stdout:
                quiet_frameworks()
                for name in names:
                    logging.getLogger(name).critical('PRIVATE-SECRET payload', exc_info=True)
                run.diagnostic('options', 'failed')
                self.assertEqual(stderr.getvalue(), 'HEVY_MCP stage=options code=failed\n')
                self.assertEqual(stdout.getvalue(), '')
        finally:
            for logger, handlers, level, propagate in saved:
                logger.handlers, logger.level, logger.propagate = handlers, level, propagate
