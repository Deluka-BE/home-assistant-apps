"""Private log store and admin Ingress tests; synthetic content only."""
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
from starlette.testclient import TestClient
from addon_logs import AddonLogs, RETENTION_SECONDS
from app import build_app
from log_ui import LogUI
from settings import load_settings, SettingsError
from health_mcp.providers.loopdata import tools
from tests.test_addon import options, TOKEN, HOST, HEADERS, rpc, PROVIDER_ENV

INGRESS = {'X-Ingress-Path':'/api/hassio_ingress/synthetic-ingress'}


class LogFixture:
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'logs.sqlite3'
        self.now = [datetime.fromisoformat('2026-12-08T10:00:00+00:00').timestamp()]
        with patch.dict(os.environ, {'TZ': 'Europe/Brussels'}):
            self.logs = AddonLogs(self.path, level='debug', clock=lambda: self.now[0])
        self.addCleanup(self.logs.close)

class LogStoreTests(LogFixture, TestCase):
    def test_levels_and_readable_local_timestamp(self):
        for level in ('debug', 'info', 'warn', 'error'):
            self.logs.emit(level, 'Safe message.')
        records = self.logs.snapshot()['records']
        self.assertEqual([r['level'] for r in records], ['DEBUG', 'INFO', 'WARN', 'ERROR'])
        self.assertEqual(records[0]['timestamp'], '2026-12-08 11:00:00+01:00')
        self.logs.set_level('warn')
        self.logs.emit('info', 'Not recorded.')
        self.logs.emit('error', 'Recorded.')
        self.assertEqual(len(self.logs.snapshot()['records']), 5)
        self.assertEqual([r['level'] for r in self.logs.snapshot('error')['records']], ['ERROR', 'ERROR'])

    def test_records_at_ten_day_boundary_are_removed(self):
        self.logs.emit('info', 'Old.')
        self.now[0] += 1
        self.logs.emit('info', 'Recent enough.')
        self.now[0] += RETENTION_SECONDS - 1
        self.logs.purge()
        self.assertEqual([r['message'] for r in self.logs.snapshot()['records']], ['Recent enough.'])
        self.assertEqual(self.logs.db.execute('SELECT COUNT(*) FROM logs').fetchone()[0], 1)

    def test_record_limit_bounds_storage_even_during_debug(self):
        with patch('addon_logs.MAX_RECORDS', 3):
            for index in range(6):
                self.logs.emit('debug', str(index))
            self.assertEqual([r['message'] for r in self.logs.snapshot()['records']], ['3', '4', '5'])

    def test_clear_persists_and_removes_old_text_from_database(self):
        marker = 'unique-old-log-marker'
        self.logs.emit('info', marker)
        before = self.logs.generation
        self.assertNotEqual(self.logs.clear(), before)
        self.assertEqual(self.logs.snapshot()['records'], [])
        reopened = AddonLogs(self.path)
        try:
            self.assertEqual(reopened.snapshot()['records'], [])
            self.assertNotIn(marker.encode(), self.path.read_bytes())
        finally:
            reopened.close()
        self.logs.emit('info', 'Only new logs.')
        self.assertEqual([r['message'] for r in self.logs.snapshot()['records']], ['Only new logs.'])

    def test_persistence_permissions_and_no_console_output(self):
        with patch('sys.stdout', new_callable=io.StringIO) as stdout, \
             patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.logs.emit('error', 'Private add-on log.')
            self.assertEqual(stdout.getvalue(), '')
            self.assertEqual(stderr.getvalue(), '')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        reopened = AddonLogs(self.path)
        try:
            self.assertEqual(len(reopened.snapshot()['records']), 1)
        finally:
            reopened.close()

    def test_symlink_database_is_rejected(self):
        target = Path(self.directory.name) / 'unrelated'
        target.write_text('leave me alone')
        link = Path(self.directory.name) / 'linked.sqlite3'
        link.symlink_to(target)
        with self.assertRaises(OSError):
            AddonLogs(link)
        self.assertEqual(target.read_text(), 'leave me alone')

class LogUITests(LogFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.ui = LogUI(self.logs)
        self.client = TestClient(self.ui, client=('172.30.32.2', 40000), headers=INGRESS)

    def test_only_real_ingress_peer_and_valid_ingress_path_are_accepted(self):
        self.assertEqual(self.client.get('/api/logs').status_code, 200)
        for peer, headers in (
            ('127.0.0.1', INGRESS),
            ('172.30.33.4', {**INGRESS, 'X-Forwarded-For': '172.30.32.2'}),
            ('172.30.32.2', {}),
            ('172.30.32.2', {'X-Ingress-Path': '/untrusted'}),
        ):
            with TestClient(self.ui, client=(peer, 1)) as client:
                self.assertEqual(client.get('/api/logs', headers=headers).status_code, 403)

    def test_page_uses_relative_urls_nonce_and_text_nodes(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['cache-control'])
        self.assertIn("script-src 'nonce-", response.headers['content-security-policy'])
        self.assertNotIn('__NONCE__', response.text)
        self.assertNotIn('__CSRF__', response.text)
        self.assertNotIn(TOKEN, response.text)
        self.assertIn("fetch('api/logs", response.text)
        self.assertIn('cell.textContent=record[key]', response.text)
        self.assertNotIn('innerHTML', response.text)

    def test_clear_requires_post_and_csrf_and_survives_new_reads(self):
        self.logs.emit('info', 'Previous log.')
        self.assertEqual(self.client.get('/api/logs/clear').status_code, 405)
        self.assertEqual(self.client.post('/api/logs/clear').status_code, 403)
        self.assertEqual(self.client.post('/api/logs/clear', headers={
            'X-Health-CSRF': 'invalid'}).status_code, 403)
        response = self.client.post('/api/logs/clear', headers={'X-Health-CSRF': self.ui.csrf})
        self.assertTrue(response.json()['cleared'])
        self.assertEqual(self.client.get('/api/logs').json()['records'], [])
        self.assertEqual(self.client.get('/api/logs').json()['records'], [])

    def test_runtime_level_and_invalid_requests(self):
        headers = {'X-Health-CSRF': self.ui.csrf}
        self.assertEqual(self.client.post('/api/log-level', json={'level': 'warn'}).status_code, 403)
        self.assertEqual(self.client.post('/api/log-level', headers=headers,
                                         json={'level': 'warn'}).status_code, 200)
        self.logs.emit('debug', 'Not recorded.')
        self.assertEqual(self.logs.snapshot()['records'], [])
        self.assertEqual(self.client.get('/api/logs?level=untrusted').status_code, 400)
        for value in (None, [], {'level': []}, {'level': 'trace'}, {'level': 'info', 'extra': 1}):
            response = self.client.post('/api/log-level', headers={
                **headers, 'Content-Type': 'application/json'}, content=json.dumps(value))
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post('/api/log-level', headers=headers,
                                         content='invalid').status_code, 415)
        self.assertEqual(self.client.post('/api/log-level', headers={
            **headers, 'Content-Type': 'application/json'}, content='x' * 1025).status_code, 413)

    def test_clearing_does_not_remove_other_addon_files(self):
        unrelated = self.path.parent / 'options.json'
        unrelated.write_text('unrelated data')
        self.client.post('/api/logs/clear', headers={'X-Health-CSRF': self.ui.csrf})
        self.assertEqual(unrelated.read_text(), 'unrelated data')


class LoggedHealthTests(LogFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, PROVIDER_ENV, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.application, self.mcp = build_app(TOKEN, HOST, self.logs)
        self.client = TestClient(self.application, base_url='http://'+HOST+':8765')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_health_records_sql_params_auth_and_raw_errors_never_logged(self):
        from health_mcp.providers.loopdata.provider import LoopdataError
        secret = 'PRIVATE-HEALTH-PII'
        with patch.object(tools.Reader, 'list', return_value={'sessions':[{'private':secret}], 'next_cursor':None}):
            response = rpc(self.client, 'tools/call', {'name':'loopdata_list_running_sessions',
                'arguments':{'start_date':'2026-10-19','end_date':'2026-10-20'}})
            self.assertFalse(response.json()['result'].get('isError', False))
        with patch.object(tools.Reader, 'get', side_effect=RuntimeError(secret+' SQL password')):
            rpc(self.client, 'tools/call', {'name':'loopdata_get_running_session', 'arguments':{'workout_id':secret}})
        output = json.dumps(self.logs.snapshot())
        for value in (secret,TOKEN,PROVIDER_ENV['LOOPDATA_PASSWORD'],'SQL password','workout_id'):
            self.assertNotIn(value, output)
        self.assertIn('loopdata_list_running_sessions', output)

    def test_log_failure_does_not_change_successful_read(self):
        with patch.object(tools.Reader, 'list', return_value={'sessions':[], 'next_cursor':None}), \
             patch.object(self.logs, 'emit', side_effect=OSError('PRIVATE-HEALTH-PII')):
            response = rpc(self.client, 'tools/call', {'name':'loopdata_list_running_sessions',
                'arguments':{'start_date':'2026-10-19','end_date':'2026-10-20'}})
            self.assertFalse(response.json()['result'].get('isError', False))

    def test_mcp_and_ingress_authentication_stay_separate(self):
        self.assertEqual(self.client.get('/api/logs', headers=HEADERS).status_code,403)
        self.assertEqual(rpc(self.client,'tools/list',headers=INGRESS).status_code,401)
        self.logs.emit('info','Old log record.')
        with TestClient(self.application.log_app,client=('172.30.32.2',1),headers=INGRESS) as ui:
            response = ui.post('/api/logs/clear',headers={'X-Health-CSRF':self.application.log_app.csrf})
            self.assertEqual(response.status_code,200)
        response = rpc(self.client,'tools/list')
        self.assertEqual(len(response.json()['result']['tools']),2)
        self.assertNotIn('Old log record.',json.dumps(self.logs.snapshot()))

    def test_logged_and_plain_contracts_match(self):
        plain,_ = build_app(TOKEN,HOST)
        with TestClient(plain,base_url='http://'+HOST+':8765') as client:
            expected = rpc(client,'tools/list').json()['result']['tools']
        self.assertEqual(rpc(self.client,'tools/list').json()['result']['tools'],expected)

    def test_health_identity_and_safe_clear_dialog(self):
        with TestClient(self.application.log_app,client=('172.30.32.2',1),headers=INGRESS) as ui:
            page = ui.get('/')
        self.assertIn('Health MCP',page.text)
        self.assertIn('Gezondheidsgegevens worden niet gewijzigd.',page.text)
        self.assertNotIn('Hevy',page.text)
        self.assertNotIn('Afspraken',page.text)
