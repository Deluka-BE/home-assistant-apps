"""Standalone boundary tests; every external connection is blocked by runner."""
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
from settings import load_settings
from hevy_mcp import server

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'synthetic-only-bearer-' + 'x' * 32
HOST = 'local-hevy-mcp'
HEADERS = {'Authorization': 'Bearer ' + TOKEN,
           'Accept': 'application/json, text/event-stream',
           'MCP-Protocol-Version': '2025-11-25'}


def options():
    return {'mcp_token': TOKEN, 'hevy_api_key': 'synthetic-api-key'}


def rpc(client, method, params=None, headers=None):
    return client.post('/mcp', headers=HEADERS if headers is None else headers,
                       json={'jsonrpc': '2.0', 'id': 1, 'method': method,
                             **({'params': params} if params is not None else {})})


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
        self.application, self.mcp = build_app(TOKEN, HOST)
        self.client = TestClient(self.application, base_url='http://' + HOST + ':8765')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_auth_origin_path_methods_host_and_body_limit(self):
        with patch.object(server, '_client') as upstream:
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

    def test_authoritative_options_and_defaults(self):
        with patch.dict(os.environ, {'HEVY_API_KEY': 'stale-key'}, clear=True):
            self.assertEqual(self.load(options()), (TOKEN, {'HEVY_API_KEY': 'synthetic-api-key'}, 'info'))
            self.assertEqual(os.environ['HEVY_API_KEY'], 'stale-key')
        for level in ('debug', 'info', 'warn', 'error'):
            self.assertEqual(self.load({**options(), 'log_level': level})[2], level)

    def test_invalid_options_redact_values(self):
        bad = [None, [], {}, {**options(), 'unknown': 'private-marker'}]
        for field, values in {
            'mcp_token': ['', 'x'*31, 'x'*513, 'x'*32+'\n', 'x'*32+' ', 'é'*32, None],
            'hevy_api_key': ['', ' ', '\nprivate-marker', 'private-marker\x7f', None, 42],
            'log_level': [None, {}, [], 1, 'private-marker'],
        }.items():
            bad.extend({**options(), field: value} for value in values)
        for item in bad:
            with self.assertRaises(ValueError) as raised:
                self.load(item)
            self.assertNotIn('private-marker', str(raised.exception))
            self.assertNotIn(TOKEN, str(raised.exception))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'options.json'
            for raw in (b'{', b'\xff'):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    load_settings(path)
            with self.assertRaises(ValueError):
                load_settings(Path(directory)/'missing')


class PackagingTests(TestCase):
    def test_arm_internal_packaging(self):
        config = yaml.safe_load((ROOT/'config.yaml').read_text())
        self.assertEqual(config['name'], 'Hevy MCP')
        self.assertEqual(config['slug'], 'hevy_mcp')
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
        self.assertEqual(config['backup_exclude'], ['hevy_logs'])
        self.assertEqual(set(config['options']), {'mcp_token','hevy_api_key','log_level'})
        for key in ('image','privileged','full_access','map'):
            self.assertNotIn(key, config)
        lock = (ROOT/'requirements.lock').read_text().lower()
        for dep in ('caldav', 'pymysql', 'pillow', 'icalendar', 'lxml'):
            self.assertNotIn(dep, lock)
        self.assertIn('mcp==2.2.0', lock)
        self.assertIn('python:3.14-slim-bookworm', (ROOT/'Dockerfile').read_text())

    def test_initialize_version_and_stateless_list(self):
        app, _ = build_app(TOKEN, HOST)
        with TestClient(app, base_url='http://'+HOST+':8765') as client:
            reply = rpc(client, 'initialize', {'protocolVersion':'2025-11-25',
                'capabilities':{},'clientInfo':{'name':'synthetic','version':'1'}})
            self.assertEqual(reply.json()['result']['serverInfo']['version'], '0.1.0-alpha.1')
            reply = rpc(client, 'tools/list')
            self.assertEqual(len(reply.json()['result']['tools']), 19)
            self.assertNotIn('mcp-session-id', reply.headers)
