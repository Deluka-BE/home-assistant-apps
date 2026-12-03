"""Fail-closed MCP boundary; credentials are never accepted in URLs or logged."""
import hmac
import http.client
import json
import os
from pathlib import Path
from starlette.responses import Response


def require_internal_network():
    """Refuse plaintext unless HAOS confirms bridge networking and no MCP mapping."""
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        raise ValueError('Internal HTTP requires HAOS Supervisor network verification')
    # A fixed direct connection avoids proxy settings and credential-bearing redirects.
    connection = http.client.HTTPConnection('supervisor', timeout=5)
    try:
        connection.request('GET', '/addons/self/info',
                           headers={'Authorization': 'Bearer ' + token})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Supervisor rejected network verification')
        result = json.loads(response.read(1024 * 1024))
        info = result['data']
        if (result.get('result') != 'ok' or info.get('host_network') is not False
                or not isinstance(info.get('network'), dict)
                or '8765/tcp' not in info['network']
                or info['network']['8765/tcp'] is not None):
            raise ValueError('MCP port is published or network information is incomplete')
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError('Internal HTTP requires bridge networking and an unpublished '
                         '8765/tcp port, confirmed by Supervisor; clear its host port '
                         'in the add-on Network settings and restart') from None
    finally:
        connection.close()


def load_settings(path='/data/options.json'):
    options = json.loads(Path(path).read_text()) if Path(path).exists() else {}
    if not options.get('mcp_enabled', False):
        return None
    token = options.get('mcp_token', '')
    if not isinstance(token, str) or len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError('MCP requires a random ASCII bearer token of at least 32 characters')
    mode = options.get('mcp_mode', 'tls')
    if mode not in ('tls', 'internal_http'):
        raise ValueError('MCP mode must be tls or internal_http')
    if mode == 'internal_http':
        require_internal_network()
        return token, None, None
    paths = []
    for field in ('mcp_certfile', 'mcp_keyfile'):
        path = Path('/ssl') / options.get(field, '')
        if not path.resolve().is_relative_to(Path('/ssl')) or not path.is_file():
            raise ValueError('MCP TLS files must exist inside /ssl')
        paths.append(str(path))
    return token, *paths


class AuthenticatedMCP:
    def __init__(self, app, token):
        self.app = app
        self.expected = ('Bearer ' + token).encode('ascii')

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = scope['headers']
        auth = [v for k, v in headers if k.lower() == b'authorization']
        if len(auth) != 1 or not hmac.compare_digest(auth[0], self.expected):
            response = Response(status_code=401, headers={'WWW-Authenticate': 'Bearer realm="apple-music-mcp"', 'Cache-Control': 'no-store'})
        elif any(k.lower() == b'origin' for k, _ in headers):
            # Inspector's local Node proxy and server-side bridges send no Origin.
            # Reject browser-origin requests rather than trusting arbitrary LAN hosts.
            response = Response(status_code=403)
        elif scope['path'] != '/mcp' or scope.get('query_string'):
            response = Response(status_code=404)
        elif scope.get('method', 'POST') != 'POST':
            response = Response(status_code=405, headers={'Allow': 'POST'})
        else:
            return await self.app(scope, receive, send)
        await response(scope, receive, send)
