import asyncio
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, '/opt/addon')
from security import AuthenticatedMCP, load_settings, require_internal_network


class SecurityTests(unittest.TestCase):
    def test_explicit_internal_mode_without_certificates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'options.json'
            token = secrets.token_urlsafe(48)
            path.write_text(json.dumps({'mcp_enabled': True, 'mcp_token': token,
                                        'mcp_mode': 'internal_http'}))
            with patch('security.require_internal_network') as verify:
                self.assertEqual(load_settings(path), (token, None, None))
                verify.assert_called_once_with()
            with patch('security.require_internal_network', side_effect=ValueError('not internal')):
                with self.assertRaises(ValueError):
                    load_settings(path)

    def test_tls_default_and_explicit_tls_never_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'options.json'
            token = secrets.token_urlsafe(48)
            for mode in (None, 'tls'):
                options = {'mcp_enabled': True, 'mcp_token': token,
                           'mcp_certfile': 'test/cert.pem', 'mcp_keyfile': 'test/key.pem'}
                if mode:
                    options['mcp_mode'] = mode
                path.write_text(json.dumps(options))
                with patch('security.require_internal_network') as verify:
                    with patch('security.Path.is_file', return_value=True):
                        self.assertEqual(load_settings(path),
                                         (token, '/ssl/test/cert.pem', '/ssl/test/key.pem'))
                    with patch('security.Path.is_file', return_value=False):
                        with self.assertRaises(ValueError):
                            load_settings(path)
                    verify.assert_not_called()
            for mode in ('http', '', None, True, [], {}):
                options['mcp_mode'] = mode
                path.write_text(json.dumps(options))
                with self.assertRaises(ValueError):
                    load_settings(path)

    def test_internal_mode_still_requires_bearer_and_disabled_has_no_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'options.json'
            with patch('security.require_internal_network') as verify:
                for token in ('', 'short', 'x' * 32 + '\n', 'é' * 32, None):
                    path.write_text(json.dumps({'mcp_enabled': True, 'mcp_token': token,
                                                'mcp_mode': 'internal_http'}))
                    with self.assertRaises(ValueError):
                        load_settings(path)
                path.write_text(json.dumps({'mcp_enabled': False, 'mcp_mode': 'internal_http'}))
                self.assertIsNone(load_settings(path))
                verify.assert_not_called()

    def test_supervisor_verification_is_direct_and_read_only(self):
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'fixture-supervisor-token'}, clear=True):
            with patch('security.http.client.HTTPConnection') as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps({'result': 'ok', 'data': {
                    'host_network': False, 'network': {'8765/tcp': None}}}).encode()
                require_internal_network()
                connect.assert_called_once_with('supervisor', timeout=5)
                connect.return_value.request.assert_called_once_with(
                    'GET', '/addons/self/info',
                    headers={'Authorization': 'Bearer fixture-supervisor-token'})
                connect.return_value.close.assert_called_once_with()

    def test_internal_network_check_fails_closed(self):
        invalid = [
            {'host_network': False, 'network': {'8765/tcp': port}}
            for port in (8765, 18765, 0, '8765', '', False)
        ] + [
            {'host_network': True, 'network': {'8765/tcp': None}},
            {'network': {'8765/tcp': None}},
            {'host_network': False, 'network': {}},
            {'host_network': False, 'network': None},
            {'host_network': False, 'network': []}, {}, None,
        ]
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'fixture-supervisor-token'}, clear=True):
            with patch('security.http.client.HTTPConnection') as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                for data in invalid:
                    response.read.return_value = json.dumps({'result': 'ok', 'data': data}).encode()
                    with self.subTest(data=data), self.assertRaises(ValueError):
                        require_internal_network()
                for status in (301, 302, 401, 403, 404, 500):
                    response.status = status
                    with self.subTest(status=status), self.assertRaises(ValueError):
                        require_internal_network()
                response.status = 200
                for payload in (b'not-json', b'[]', b'null', b'{}',
                                b'{"result":"error","data":{"host_network":false,"network":{"8765/tcp":null}}}'):
                    response.read.return_value = payload
                    with self.subTest(payload=payload), self.assertRaises(ValueError):
                        require_internal_network()
                connect.return_value.request.side_effect = TimeoutError('fixture-secret')
                with self.assertRaises(ValueError) as error:
                    require_internal_network()
                self.assertNotIn('fixture-secret', str(error.exception))
        with patch.dict('os.environ', {}, clear=True), patch('security.http.client.HTTPConnection') as connect:
            with self.assertRaises(ValueError):
                require_internal_network()
            connect.assert_not_called()

    def test_defaults_and_invalid_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'options.json'
            self.assertIsNone(load_settings(path))
            for options in ({}, {'mcp_enabled': False}):
                path.write_text(json.dumps(options))
                self.assertIsNone(load_settings(path))
            for token in ('', 'short', 'x' * 32 + '\n', 'é' * 32, None):
                path.write_text(json.dumps({'mcp_enabled': True, 'mcp_token': token}))
                with self.assertRaises(ValueError):
                    load_settings(path)
            path.write_text(json.dumps({'mcp_enabled': True, 'mcp_token': secrets.token_urlsafe(48),
                                        'mcp_certfile': '../etc/passwd'}))
            with self.assertRaises(ValueError):
                load_settings(path)

    def test_boundary(self):
        async def run():
            token = secrets.token_urlsafe(48)
            called = []
            async def app(scope, receive, send):
                called.append(scope)
            secured = AuthenticatedMCP(app, token)
            for method in ('GET', 'POST', 'DELETE', 'OPTIONS'):
                for headers in ([], [(b'authorization', b'Bearer wrong')],
                                [(b'authorization', ('Bearer ' + token).encode())] * 2):
                    messages = []
                    async def send(message):
                        messages.append(message)
                    await secured({'type': 'http', 'method': method, 'path': '/mcp',
                                   'headers': headers}, None, send)
                    self.assertEqual(messages[0]['status'], 401)
            for method in ('GET', 'DELETE', 'OPTIONS'):
                messages = []
                async def send(message):
                    messages.append(message)
                await secured({'type': 'http', 'method': method, 'path': '/mcp',
                               'headers': [(b'authorization', ('Bearer ' + token).encode())]}, None, send)
                self.assertEqual(messages[0]['status'], 405)
            self.assertEqual(called, [])
            for scheme in ('http', 'https'):
                for extra, path, query, expected in (
                    ([(b'origin', b'https://example.invalid')], '/mcp', b'', 403),
                    ([(b'Origin', b'')], '/mcp', b'', 403),
                    ([], '/mcp', b'token=ignored', 404),
                    ([], '/vnc.html', b'', 404),
                ):
                    messages = []
                    async def send(message):
                        messages.append(message)
                    await secured({'type': 'http', 'scheme': scheme, 'method': 'POST',
                                   'path': path, 'query_string': query, 'headers': [
                                       (b'authorization', ('Bearer ' + token).encode())] + extra}, None, send)
                    self.assertEqual(messages[0]['status'], expected)
            self.assertEqual(called, [])
            await secured({'type': 'http', 'path': '/mcp', 'headers': [
                (b'authorization', ('Bearer ' + token).encode())]}, None, None)
            self.assertEqual(len(called), 1)
        asyncio.run(run())

if __name__ == '__main__':
    unittest.main()
