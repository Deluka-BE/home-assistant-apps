"""Account-free Docker bridge test: simulated Supervisor, real facade/SDK over HTTP.

Run `serve` in a container with --add-host supervisor:127.0.0.1 and NO -p;
run `probe http://<server-container>:8765/mcp` in a sibling container.
Only the fixture Supervisor and upstream browser/API are mocked.
"""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import ModuleType
from unittest.mock import Mock, patch

TOKEN = 'local-fixture-bearer-not-a-real-secret-0000'


def serve():
    import uvicorn
    directory = Path(__file__).resolve().parents[1]
    if not (directory / 'server.py').exists():
        directory = Path('/opt/addon')
    sys.path.insert(0, str(directory))
    from security import AuthenticatedMCP, load_settings

    class SupervisorFixture(BaseHTTPRequestHandler):
        def do_GET(self):
            if (self.path != '/addons/self/info'
                    or self.headers.get('Authorization') != 'Bearer supervisor-fixture-only'):
                self.send_error(403)
                return
            data = json.dumps({'result': 'ok', 'data': {
                'host_network': False, 'network': {'8765/tcp': None}}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    supervisor = ThreadingHTTPServer(('127.0.0.1', 80), SupervisorFixture)
    threading.Thread(target=supervisor.serve_forever, daemon=True).start()
    os.environ['SUPERVISOR_TOKEN'] = 'supervisor-fixture-only'
    package = ModuleType('applemusic_mcp')
    package.browser = Mock()
    package.amp_api = Mock()
    auth = ModuleType('applemusic_mcp.auth')
    auth.save_user_token = Mock()
    spec = importlib.util.spec_from_file_location('fixture_facade', directory / 'server.py')
    facade = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'applemusic_mcp': package, 'applemusic_mcp.auth': auth}):
        spec.loader.exec_module(facade)
    package.browser._engine.submit.assert_not_called()
    with tempfile.TemporaryDirectory() as temporary:
        options = Path(temporary) / 'options.json'
        options.write_text(json.dumps({'mcp_enabled': True, 'mcp_mode': 'internal_http',
                                       'mcp_token': TOKEN}))
        token, cert, key = load_settings(options)
        assert cert is None and key is None
        uvicorn.run(AuthenticatedMCP(facade.mcp.streamable_http_app(), token),
                    host='0.0.0.0', port=8765, ssl_certfile=cert, ssl_keyfile=key,
                    access_log=False, limit_concurrency=32, timeout_keep_alive=5)


async def probe(url):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    headers = {'Authorization': 'Bearer ' + TOKEN}
    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        # Bound startup wait; authentication failure proves the listener is ready.
        for attempt in range(100):
            try:
                response = await client.post(url)
                assert response.status_code == 401
                break
            except httpx.ConnectError:
                if attempt == 99:
                    raise
                await asyncio.sleep(0.1)
        for method in ('GET', 'POST', 'DELETE', 'OPTIONS'):
            for auth in ({}, {'Authorization': 'Bearer wrong'}):
                assert (await client.request(method, url, headers=auth)).status_code == 401
        for origin in ('https://example.invalid', '', 'null'):
            assert (await client.post(url, headers={**headers, 'Origin': origin})).status_code == 403
        for method in ('GET', 'DELETE', 'OPTIONS'):
            assert (await client.request(method, url, headers=headers)).status_code == 405
        assert (await client.post(url + '?token=ignored', headers=headers)).status_code == 404
        assert (await client.post(url.replace('/mcp', '/vnc.html'), headers=headers)).status_code == 404
        assert (await client.post(url, headers=list(headers.items()) * 2)).status_code == 401
        for version in ('2025-03-26', '2025-06-18', '2025-11-25'):
            response = await client.post(url, headers={**headers, 'Accept': 'application/json, text/event-stream'}, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                    'protocolVersion': version, 'capabilities': {},
                    'clientInfo': {'name': 'internal-http-fixture', 'version': '1'}}})
            assert response.status_code == 200
            assert response.json()['result']['protocolVersion'] == version
    async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, session_id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await session.send_ping()
                assert session_id() is None
                tools = await session.list_tools()
                assert {'list_playlists', 'resolve_isrc', 'browser_settings_info'} <= {t.name for t in tools.tools}
                assert (await session.call_tool('resolve_isrc', {'isrcs': ['invalid']})).isError
    print('Internal HTTP: auth, Origin, paths, methods, 2025 negotiation, initialize/ping/list/call PASS')


if __name__ == '__main__':
    if sys.argv[1] == 'serve':
        serve()
    elif sys.argv[1] == 'probe':
        asyncio.run(probe(sys.argv[2]))
    else:
        raise SystemExit('Expected serve or probe <url>')
