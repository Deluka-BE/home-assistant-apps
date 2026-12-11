"""Synthetic options, Supervisor and CalDAV; no external service traffic."""
import asyncio
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
import yaml
from mcp.server import MCPServer
from starlette.testclient import TestClient
from app import build_app
from security import require_internal_network
from settings import load_settings, CALENDAR_ENV
import run
from hevy_mcp.providers.calendar import tools, provider
from tests.test_calendar import calendar_env
from tests import test_calendar_mutation_auth as mutation_fixture

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'synthetic-only-bearer-' + 'x' * 32
HOST = 'local-caldav-mcp'
HEADERS = {'Authorization': 'Bearer ' + TOKEN,
           'Accept': 'application/json, text/event-stream',
           'MCP-Protocol-Version': '2025-11-25'}


def options():
    result = {k: calendar_env()[v] for k, v in CALENDAR_ENV.items()}
    result['caldav_timeout'] = 10
    result['mcp_token'] = TOKEN
    return result


def rpc(client, method, params=None, headers=None):
    return client.post('/mcp', headers=HEADERS if headers is None else headers,
                       json={'jsonrpc': '2.0', 'id': 1, 'method': method,
                             **({'params': params} if params is not None else {})})


class OptionsTests(TestCase):
    def load(self, value):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'options.json'
            path.write_text(json.dumps(value))
            before = path.read_bytes()
            try:
                return load_settings(path)
            finally:
                self.assertEqual(path.read_bytes(), before)

    def test_options_are_authoritative_and_do_not_mutate_file(self):
        with patch.dict(os.environ, {'CALDAV_PASSWORD': 'stale-secret'}, clear=True):
            token, env, level = self.load(options())
            self.assertEqual(token, TOKEN)
            self.assertEqual(env, calendar_env())
            self.assertEqual(level, 'info')
            self.assertEqual(os.environ['CALDAV_PASSWORD'], 'stale-secret')

    def test_missing_unknown_malformed_and_wrong_types_fail_closed(self):
        bad = [None, [], {}, {**options(), 'unknown': 'private-marker'},
               {k: v for k, v in options().items() if k != 'caldav_password'}]
        for key, values in {
            'mcp_token': ['', 'x'*31, 'x'*513, 'x'*32+'\n', 'x'*32+'\x7f', 'é'*32, None],
            'caldav_timeout': [True, '10', 0, 61],
            'caldav_password': ['', 'private-marker'],
            'caldav_url': ['http://caldav.icloud.com/', 'https://private-marker.invalid'],
            'caldav_username': [None, 42],
        }.items():
            bad.extend({**options(), key: value} for value in values)
        for value in bad:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ValueError) as raised:
                    self.load(value)
                self.assertNotIn('private-marker', str(raised.exception))
                self.assertNotIn(TOKEN, str(raised.exception))


    def test_invalid_provider_options_report_only_safe_field_diagnostics(self):
        for key, value, message in (
            ('caldav_url', 'https://private-marker.invalid', 'caldav_url must be'),
            ('caldav_password', 'private-marker', 'caldav_password is not'),
            ('caldav_username', ' private-marker', 'surrounding whitespace'),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError) as raised:
                self.load({**options(), key: value})
            self.assertIn(message, str(raised.exception))
            self.assertNotIn('private-marker', str(raised.exception))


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
        self.environment = patch.dict(os.environ, calendar_env(), clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.application, self.mcp = build_app(TOKEN, HOST)
        self.client = TestClient(self.application, base_url='http://' + HOST + ':8765')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def call(self, name, args):
        response = rpc(self.client, 'tools/call', {'name': name, 'arguments': args})
        self.assertEqual(response.status_code, 200)
        value = response.json()['result']
        self.assertFalse(value.get('isError', False), value)
        if 'structuredContent' in value:
            return value['structuredContent']
        return json.loads(value['content'][0]['text'])

    def test_initialize_and_exact_seven_upstream_contracts(self):
        init = rpc(self.client, 'initialize', {'protocolVersion': '2025-11-25',
                   'capabilities': {}, 'clientInfo': {'name': 'mock-mcphub', 'version': '1'}})
        self.assertEqual(init.status_code, 200)
        version = yaml.safe_load((ROOT/'config.yaml').read_text())['version']
        self.assertEqual(init.json()['result']['serverInfo']['version'], version)
        response = rpc(self.client, 'tools/list')
        reference = MCPServer('reference')
        tools.register(reference)
        expected = [t.model_dump(by_alias=True, exclude_none=True)
                    for t in asyncio.run(reference.list_tools())]
        self.assertEqual(response.json()['result']['tools'], expected)
        self.assertEqual(len(expected), 7)
        # A sessionless request remains usable without an initialize handshake.
        self.assertNotIn('mcp-session-id', response.headers)

    def test_auth_origin_path_methods_host_and_body_limit(self):
        with patch.object(provider, 'configured_provider') as upstream:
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

    def test_all_seven_tools_over_http_with_prepared_fake_dav_requests(self):
        fixture = mutation_fixture.PreparedMutationAuthTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        f = fixture.f
        with patch.object(provider, 'configured_provider', return_value=f.p):
            calendars = self.call('calendar_list_calendars', {})
            self.assertEqual(calendars['calendars'][0]['id'], f.info.id)
            created = self.call('calendar_create_event', f.args)
            eid = created['event_id']
            self.assertTrue(eid.startswith('ce2.'))
            self.assertEqual(self.call('calendar_get_event', {'event_id': eid})['uid'], created['uid'])
            events = self.call('calendar_list_events', {'start_datetime': '2026-09-29T00:00:00Z',
                               'end_datetime': '2026-09-30T00:00:00Z'})
            self.assertEqual(events['events'][0]['event_id'], eid)
            self.call('calendar_get_timezone_diagnostic', {'calendar_id': f.info.id})
            updated = self.call('calendar_update_event', {'event_id': eid, 'title': 'Updated',
                                'start': f.args['start'], 'end': f.args['end']})
            self.assertEqual(updated['title'], '📅 Updated')
            self.call('calendar_delete_event', {'event_id': eid})
        methods = [request.method for request, _ in fixture.requests]
        self.assertEqual(methods.count('PUT'), 2)
        self.assertEqual(methods.count('DELETE'), 1)

    def test_wire_failures_do_not_expose_upstream_secrets(self):
        marker = 'private-upstream-marker'
        with patch.object(provider, 'configured_provider', side_effect=RuntimeError(marker)):
            response = rpc(self.client, 'tools/call', {'name': 'calendar_list_calendars', 'arguments': {}})
            self.assertTrue(response.json()['result']['isError'])
            self.assertNotIn(marker, response.text)
        with patch.object(provider, 'configured_provider') as upstream:
            response = rpc(self.client, 'tools/call', {'name': 'calendar_delete_event',
                           'arguments': {'event_id': marker, marker: marker}})
            self.assertTrue(response.json()['result']['isError'])
            self.assertNotIn(marker, response.text)
            upstream.assert_not_called()

    def test_http_create_retry_and_recurring_delete_preserve_provider_guards(self):
        fixture = mutation_fixture.PreparedMutationAuthTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with patch.object(provider, 'configured_provider', return_value=fixture.f.p):
            created = self.call('calendar_create_event', fixture.f.args)
            retried = self.call('calendar_create_event', fixture.f.args)
            self.assertEqual(created, retried)
            puts = [r for r, _ in fixture.requests if r.method == 'PUT']
            # Retrying the same intent performs a conditional create against the
            # same resource; a 412 reads it back instead of duplicating it.
            self.assertEqual(len(puts), 2)
            self.assertEqual(puts[0].url, puts[1].url)
            for request in puts:
                self.assertEqual(request.headers['If-None-Match'], '*')
            offset = len(fixture.requests)
            event_id = fixture.token(recurring=True)
            before = fixture.f.store[fixture.target]
            deleted = self.call('calendar_delete_event', {'event_id': event_id})
            self.assertEqual(deleted, {'deleted': True, 'event_id': event_id})
            requests = fixture.requests[offset:]
            self.assertEqual([r.method for r, _ in requests], ['GET', 'PUT'])
            self.assertEqual(requests[1][0].headers['If-Match'], fixture.etag)
            self.assertEqual(fixture.f.store[fixture.target].replace(
                b'EXDATE:20260929T100000Z\r\n', b''), before)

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
    def test_arm64_local_build_no_published_ports_or_gateway(self):
        config = yaml.safe_load((ROOT/'config.yaml').read_text())
        self.assertEqual(config['arch'], ['aarch64'])
        self.assertIs(config['host_network'], False)
        self.assertEqual(config['ports'], {'8765/tcp': None})
        self.assertEqual(config['boot'], 'manual')
        self.assertIs(config['ingress'], True)
        self.assertEqual(config['ingress_port'], 8765)
        self.assertIs(config['panel_admin'], True)
        self.assertIn('caldav_logs/*', config['backup_exclude'])
        for field in ('image', 'privileged', 'full_access', 'map'):
            self.assertNotIn(field, config)
        self.assertEqual(set(config['options']), set(options()) | {'log_level'})
        dockerfile = (ROOT/'Dockerfile').read_text()
        self.assertIn('python:3.14-slim-bookworm', dockerfile)
        self.assertNotIn('--platform=linux/amd64', dockerfile)
        self.assertNotIn('docker/start.py', dockerfile)
        self.assertEqual((ROOT/'requirements.lock').read_bytes(),
                         (ROOT/'docker/requirements.lock').read_bytes())

    def test_vendored_provider_bytes_match_verified_upstream_blobs(self):
        manifest = json.loads((ROOT/'UPSTREAM.json').read_text())
        self.assertEqual(manifest['commit'], '184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf')
        for entry in manifest['files']:
            path = entry['path']
            if not (path.startswith('hevy_mcp/') or path.startswith('tests/test_calendar')
                    or path.startswith('docker/requirements')):
                continue
            data = (ROOT/path).read_bytes()
            expected = manifest.get('test_adaptations', {}).get(path, {}).get(
                'adapted_blob_sha', entry['sha'])
            self.assertEqual(hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest(),
                             expected, path)

    def test_startup_refuses_before_binding_and_redacts_errors(self):
        for failing in ('load_settings', 'require_internal_network', 'build_app'):
            with patch('run.load_settings', return_value=(TOKEN, calendar_env(), 'info')) as settings, \
                 patch('run.require_internal_network', return_value=HOST) as network, \
                 patch('run.build_app', return_value=(Mock(), Mock())) as app, \
                 patch('run.uvicorn.run') as serve, patch('run.AddonLogs') as log_factory, \
                 patch('sys.stderr', new_callable=io.StringIO) as stderr:
                {'load_settings': settings, 'require_internal_network': network,
                 'build_app': app}[failing].side_effect = ValueError('private-marker')
                self.assertEqual(run.main(), 1)
                stage = {'load_settings': 'options', 'require_internal_network': 'network',
                         'build_app': 'application'}[failing]
                output = str(log_factory.return_value.emit.call_args_list)
                self.assertIn(f'[{stage}]', output)
                self.assertNotIn('private-marker', output)
                self.assertEqual(stderr.getvalue(), '')
                serve.assert_not_called()

    def test_startup_explains_empty_token_and_published_port(self):
        for failed_check, expected in (('options', 'mcp_token must contain'),
                                       ('network', 'A host port is published')):
            with self.subTest(failed_check=failed_check), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'options.json'
                values = options()
                if failed_check == 'options':
                    values['mcp_token'] = 'private-marker'
                path.write_text(json.dumps(values))
                response = Mock(status=200)
                response.read.return_value = json.dumps({
                    'result': 'ok', 'data': {'host_network': False,
                    'network': {'8765/tcp': 8765}, 'hostname': 'private-marker'}
                }).encode()
                with patch('run.load_settings', side_effect=lambda: load_settings(path)), \
                     patch.dict(os.environ, {'SUPERVISOR_TOKEN': 'synthetic-supervisor'}, clear=True), \
                     patch('security.http.client.HTTPConnection') as connection, \
                     patch('run.uvicorn.run') as serve, \
                     patch('run.AddonLogs') as log_factory, \
                     patch('sys.stderr', new_callable=io.StringIO) as stderr:
                    connection.return_value.getresponse.return_value = response
                    self.assertEqual(run.main(), 1)
                    output = str(log_factory.return_value.emit.call_args_list)
                    self.assertIn(f'[{failed_check}]', output)
                    self.assertIn(expected, output)
                    self.assertNotIn('private-marker', output)
                    self.assertEqual(stderr.getvalue(), '')
                    serve.assert_not_called()

    def test_startup_runs_one_worker_without_proxy_or_access_logs(self):
        application = Mock()
        with patch.dict(os.environ, {}, clear=True), \
             patch('run.load_settings', return_value=(TOKEN, calendar_env(), 'info')), \
             patch('run.require_internal_network', return_value=HOST), \
             patch('run.build_app', return_value=(application, Mock())), \
             patch('run.uvicorn.run') as serve, patch('run.AddonLogs') as log_factory:
            self.assertEqual(run.main(), 0)
            self.assertEqual(os.environ['CALDAV_PASSWORD'], calendar_env()['CALDAV_PASSWORD'])
            self.assertIs(serve.call_args.args[0], application)
            kwargs = serve.call_args.kwargs
            self.assertFalse(kwargs['proxy_headers'])
            self.assertFalse(kwargs['access_log'])
            self.assertEqual(kwargs['workers'], 1)
            self.assertEqual(kwargs['port'], 8765)
            self.assertIsNone(kwargs['log_config'])
            self.assertIsNone(kwargs['log_level'])
            log_factory.return_value.close.assert_called_once()
