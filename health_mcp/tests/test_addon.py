"""Synthetic standalone transport/options tests; no database or live listener."""
import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
import yaml
from starlette.testclient import TestClient
from app import build_app
from security import require_internal_network
from settings import load_settings, LOOPDATA_ENV
from health_mcp.providers.loopdata import tools
from tests.test_loopdata import ENV

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'synthetic-only-bearer-' + 'x'*32
HOST = 'local-health-mcp'
PROVIDER_ENV = {**ENV, 'LOOPDATA_CA_FILE':''}
HEADERS = {'Authorization':'Bearer '+TOKEN, 'Accept':'application/json, text/event-stream',
           'MCP-Protocol-Version':'2025-11-25'}


def options():
    return {'mcp_token':TOKEN, 'loopdata_host':PROVIDER_ENV['LOOPDATA_HOST'],
            'loopdata_port':3306, 'loopdata_username':PROVIDER_ENV['LOOPDATA_USERNAME'],
            'loopdata_password':PROVIDER_ENV['LOOPDATA_PASSWORD'], 'loopdata_timeout':10,
            'loopdata_tls_mode':'off', 'loopdata_ca_file':''}


def rpc(client, method, params=None, headers=None):
    return client.post('/mcp', headers=HEADERS if headers is None else headers,
                       json={'jsonrpc':'2.0','id':1,'method':method,
                             **({'params':params} if params is not None else {})})


class NetworkTests(TestCase):
    def verify(self, info, status=200, raw=None):
        response = Mock(status=status)
        response.read.return_value = raw if raw is not None else json.dumps(info).encode()
        connection = Mock()
        connection.getresponse.return_value = response
        with patch.dict(os.environ, {'SUPERVISOR_TOKEN': 'synthetic-supervisor'}, clear=True), \
             patch('security.http.client.HTTPConnection', return_value=connection) as factory:
            try:
                return require_internal_network()
            finally:
                factory.assert_called_once_with('supervisor', timeout=5)
                connection.request.assert_called_once_with('GET', '/addons/self/info',
                    headers={'Authorization': 'Bearer synthetic-supervisor'})
                response.read.assert_called_once_with(65537) if status == 200 else None
                connection.close.assert_called_once()

    def info(self):
        return {'result': 'ok', 'data': {'host_network': False,
                'network': {'8765/tcp': None}, 'hostname': HOST}}

    def test_accept_only_verified_internal_network(self):
        self.assertEqual(self.verify(self.info()), HOST)
        for changed in ({'host_network': True}, {'host_network': None}, {'network': {}},
                        {'network': {'8765/tcp': 8765}}, {'network': {'8765/tcp': False}},
                        {'network': {'8765/tcp': None, '80/tcp': 80}},
                        {'hostname': 'evil.invalid/path'}, {'hostname': None}):
            value = self.info()
            value['data'].update(changed)
            with self.assertRaises(ValueError):
                self.verify(value)
        for raw in (b'{', b'[]', b'x'*65537):
            with self.assertRaises(ValueError):
                self.verify(None, raw=raw)
        for status in (301, 401, 403, 500):
            with self.assertRaises(ValueError):
                self.verify(None, status=status)

    def test_missing_token_and_transport_failure_do_not_fall_back(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch('security.http.client.HTTPConnection') as factory:
            with self.assertRaises(ValueError):
                require_internal_network()
            factory.assert_not_called()
        with patch.dict(os.environ, {'SUPERVISOR_TOKEN': 'synthetic-supervisor'}), \
             patch('security.http.client.HTTPConnection') as factory:
            factory.return_value.request.side_effect = OSError('private-marker')
            with self.assertRaises(ValueError) as raised:
                require_internal_network()
            self.assertNotIn('private-marker', str(raised.exception))
            factory.return_value.close.assert_called_once()

class TransportTests(TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, PROVIDER_ENV, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.application, self.mcp = build_app(TOKEN, HOST)
        self.client = TestClient(self.application, base_url='http://' + HOST + ':8765')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_auth_origin_path_methods_host_and_body_limit(self):
        with patch.object(tools.Reader, 'query') as upstream:
            for auth in (None, '', 'Bearer wrong', 'Basic '+TOKEN, 'bearer '+TOKEN):
                headers = {k:v for k,v in HEADERS.items() if k != 'Authorization'}
                if auth is not None:
                    headers['Authorization'] = auth
                response = rpc(self.client, 'tools/list', headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertIn('Bearer', response.headers['www-authenticate'])
            duplicate = list(HEADERS.items()) + [('Authorization', 'Bearer '+TOKEN)]
            self.assertEqual(self.client.post('/mcp', headers=duplicate, json={}).status_code, 401)
            for origin in ('https://example.invalid', 'null', ''):
                self.assertEqual(rpc(self.client, 'tools/list', headers={**HEADERS, 'Origin': origin}).status_code, 403)
            for path in ('/mcp/', '/mcp?token='+TOKEN, '/health', '/sse', '/other'):
                self.assertEqual(self.client.post(path, headers=HEADERS, json={}).status_code, 404)
            for method in ('GET', 'DELETE', 'PUT', 'OPTIONS'):
                response = self.client.request(method, '/mcp', headers=HEADERS)
                self.assertEqual(response.status_code, 405)
            self.assertEqual(rpc(self.client, 'tools/list', headers={**HEADERS, 'Host': 'evil.invalid'}).status_code, 421)
            self.assertEqual(self.client.post('/mcp', headers={**HEADERS, 'Content-Type': 'application/json'},
                                             content=b'x'*65537).status_code, 413)
            upstream.assert_not_called()

    def test_lifespan_can_restart_with_a_fresh_application(self):
        # A second instance must own and close its session manager independently.
        application, _ = build_app(TOKEN, HOST)
        with TestClient(application, base_url='http://' + HOST + ':8765') as client:
            self.assertEqual(rpc(client, 'tools/list').status_code, 200)
            notification = {'jsonrpc': '2.0', 'method': 'notifications/initialized'}
            self.assertEqual(client.post('/mcp', headers=HEADERS,
                                         json=notification).status_code, 202)
        self.assertEqual(rpc(self.client, 'tools/list').status_code, 200)

class PackagingTests(TestCase):
    def test_arm_internal_packaging(self):
        config = yaml.safe_load((ROOT/'config.yaml').read_text())
        self.assertEqual(config['name'], 'Health MCP')
        self.assertEqual(config['slug'], 'health_mcp')
        self.assertEqual(config['version'], '0.1.0-alpha.1')
        self.assertEqual(config['arch'], ['aarch64'])
        self.assertEqual(config['ports'], {'8765/tcp': None})
        self.assertIs(config['host_network'], False)
        self.assertIs(config['init'], False)
        self.assertEqual(config['startup'], 'application')
        self.assertEqual(config['boot'], 'manual')
        self.assertIs(config['ingress'], True)
        self.assertIs(config['panel_admin'], True)
        self.assertEqual(config['ingress_port'], 8765)
        self.assertEqual(config['backup_exclude'], ['health_logs'])
        self.assertEqual(set(config['options']), set(options()) | {'log_level'})
        for key in ('image','privileged','full_access','map'):
            self.assertNotIn(key, config)
        lock = (ROOT/'requirements.lock').read_text().lower()
        for dep in ('caldav', 'pillow', 'icalendar', 'lxml', 'websockets'):
            self.assertNotIn(dep, lock)
        self.assertIn('mcp==2.2.0', lock)
        self.assertIn('pymysql==1.1.2', lock)
        self.assertIn('python:3.14-slim-bookworm', (ROOT/'Dockerfile').read_text())

    def test_initialize_version_and_stateless_list(self):
        self.environment = patch.dict(os.environ, PROVIDER_ENV, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        app, _ = build_app(TOKEN, HOST)
        with TestClient(app, base_url='http://'+HOST+':8765') as client:
            reply = rpc(client, 'initialize', {'protocolVersion':'2025-11-25',
                'capabilities':{},'clientInfo':{'name':'synthetic','version':'1'}})
            self.assertEqual(reply.json()['result']['serverInfo']['version'], '0.1.0-alpha.1')
            reply = rpc(client, 'tools/list')
            self.assertEqual(len(reply.json()['result']['tools']), 2)
            self.assertNotIn('mcp-session-id', reply.headers)


class OptionsTests(TestCase):
    def load(self, value):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'options.json'
            path.write_text(json.dumps(value))
            original = path.read_bytes()
            try:
                return load_settings(path)
            finally:
                self.assertEqual(path.read_bytes(), original)

    def test_authoritative_fields_default_level_and_token_separation(self):
        with patch.dict(os.environ, {'LOOPDATA_ENABLED':'false','LOOPDATA_PASSWORD':'stale'}, clear=True):
            token, env, level = self.load(options())
            self.assertEqual(token, TOKEN)
            self.assertEqual(env, PROVIDER_ENV)
            self.assertEqual(level, 'info')
            self.assertEqual(os.environ['LOOPDATA_PASSWORD'], 'stale')
        for level in ('debug','info','warn','error'):
            self.assertEqual(self.load({**options(), 'log_level':level})[2], level)
        with self.assertRaises(ValueError):
            self.load({**options(), 'loopdata_password':TOKEN})

    def test_options_strict_types_bounds_unknown_keys_and_error_redaction(self):
        invalid = [None, [], {}, {**options(),'unknown':'PRIVATE-PII'}]
        for field, values in {
            'mcp_token':['', 'x'*31, 'x'*513, 'x'*32+' ', 'x'*32+'\n', 'é'*32, None],
            'loopdata_host':['', ' PRIVATE-PII', 'PRIVATE-PII\n', None],
            'loopdata_username':['', ' PRIVATE-PII', None],
            'loopdata_password':['', 'PRIVATE-PII\n', None, 42],
            'loopdata_port':[True, '3306', 0, 65536],
            'loopdata_timeout':[False, '10', 0, 31],
            'loopdata_tls_mode':['', 'require', None, 'auto'],
            'loopdata_ca_file':['relative', '../PRIVATE-PII', '/x/../PRIVATE-PII', '/PRIVATE-PII\n', None],
            'log_level':[None, [], 'trace', 1],
        }.items():
            invalid.extend({**options(),field:v} for v in values)
        for value in invalid:
            with self.assertRaises(ValueError) as raised:
                self.load(value)
            self.assertNotIn('PRIVATE-PII', str(raised.exception))
            self.assertNotIn(TOKEN, str(raised.exception))
        for field in options():
            with self.assertRaises(ValueError):
                self.load({k:v for k,v in options().items() if k != field})

    def test_bad_json_missing_file_and_verify_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'options.json'
            for raw in (b'{', b'\xff'):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    load_settings(path)
            with self.assertRaises(ValueError):
                load_settings(Path(directory)/'missing')
        self.assertEqual(yaml.safe_load((ROOT/'config.yaml').read_text())['options']['loopdata_tls_mode'], 'verify')
        _, env, _ = self.load({**options(),'loopdata_tls_mode':'verify'})
        self.assertEqual(env['LOOPDATA_TLS_MODE'], 'verify')


class HTTPDatabaseTests(TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, PROVIDER_ENV, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.application, self.mcp = build_app(TOKEN, HOST)
        self.client = TestClient(self.application, base_url='http://'+HOST+':8765')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_both_read_tools_over_http_with_mock_database_only(self):
        from datetime import datetime
        from health_mcp.providers.loopdata.provider import Reader
        raw = (ROOT/'tests/fixtures/loopdata_synthetic.json').read_text()
        rows = [[('synthetic-workout-1', datetime(2026,10,19,3), 5.44, 2501.95)],
                [('synthetic-workout-1', datetime(2026,10,19,3), 5.44, 2501.95, len(raw.encode()), raw)]]
        connection, cursor = Mock(), Mock()
        connection.cursor.return_value = cursor
        cursor.fetchall.side_effect = rows
        class Injected(Reader):
            def __init__(self, settings):
                super().__init__(settings, connect=Mock(return_value=connection))
        with patch.object(tools, 'Reader', Injected):
            for name,args in [
                    ('loopdata_list_running_sessions', {'start_date':'2026-10-19','end_date':'2026-10-20','limit':1}),
                    ('loopdata_get_running_session', {'workout_id':'synthetic-workout-1'})]:
                response = rpc(self.client, 'tools/call', {'name':name,'arguments':args})
                self.assertEqual(response.status_code, 200)
                result = response.json()['result']
                self.assertFalse(result.get('isError', False))
                data = result.get('structuredContent')
                if data is None:
                    data = json.loads(result['content'][0]['text'])
                if 'sessions' in data:
                    self.assertEqual(len(data['sessions']), 1)
                else:
                    self.assertTrue(data['coverage']['personal_metadata_excluded'])
                self.assertNotIn('metadata-secret', response.text)
        self.assertEqual(connection.close.call_count, 2)
        for call in cursor.execute.call_args_list:
            self.assertTrue(call.args[0].startswith(('SELECT ', "SET time_zone = '+00:00'")))

    def test_sql_injection_and_errors_are_safe_and_extra_arguments_cannot_change_sql(self):
        with patch.object(tools.Reader, 'query') as query:
            r = rpc(self.client, 'tools/call', {'name':'loopdata_get_running_session',
                'arguments':{'workout_id':"x' OR 1=1"}})
            self.assertTrue(r.json()['result']['isError'])
            query.assert_not_called()
        # Upstream MCP arguments ignore unknown keys. Preserve that contract;
        # ignored fields must never become SQL identifiers or connection options.
        with patch.object(tools.Reader, 'query', return_value=[]) as query:
            r = rpc(self.client, 'tools/call', {'name':'loopdata_get_running_session',
                'arguments':{'workout_id':'valid','private-field':'PRIVATE-PII'}})
            self.assertTrue(r.json()['result']['isError'])
            self.assertNotIn('PRIVATE-PII', r.text)
            self.assertNotIn('PRIVATE-PII', str(query.call_args))
            self.assertEqual(query.call_args.args[1][-1], 'valid')
        with patch.object(tools.Reader, 'query', side_effect=RuntimeError('PRIVATE-PII password SQL parameters')):
            r = rpc(self.client, 'tools/call', {'name':'loopdata_get_running_session','arguments':{'workout_id':'valid'}})
            self.assertTrue(r.json()['result']['isError'])
            self.assertNotIn('PRIVATE-PII', r.text)
            self.assertIn('loopdata_read_failed', r.text)

    def test_registration_never_authenticates_or_connects(self):
        with patch('pymysql.connections.Connection') as connect:
            build_app(TOKEN, HOST)
            connect.assert_not_called()
