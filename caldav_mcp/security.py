"""Internal HTTP only, verified by Supervisor before binding a listener."""
import hmac
import http.client
import json
import os
import re
from starlette.responses import Response

PORT = 8765


def require_internal_network():
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        raise ValueError('Internal HTTP requires HAOS Supervisor network verification.')
    # Fixed host and path, direct socket, no proxies, redirects or retries.
    connection = http.client.HTTPConnection('supervisor', timeout=5)
    try:
        connection.request('GET', '/addons/self/info',
                           headers={'Authorization': 'Bearer ' + token})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError()
        body = response.read(65537)
        if len(body) > 65536:
            raise ValueError()
        result = json.loads(body)
        info = result['data']
        network = info.get('network')
        hostname = info.get('hostname')
        if (result.get('result') != 'ok' or info.get('host_network') is not False
                or not isinstance(network, dict) or '8765/tcp' not in network
                or any(value is not None for value in network.values())
                or not isinstance(hostname, str)
                or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', hostname)):
            raise ValueError()
        return hostname
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError('Supervisor must confirm bridge networking, an internal hostname '
                         'and no published host ports before HTTP can start.') from None
    finally:
        connection.close()


class BearerBoundary:
    def __init__(self, app, token):
        self.app = app
        if (not isinstance(token, str) or not 32 <= len(token) <= 512
                or any(not 33 <= ord(c) <= 126 for c in token)):
            raise ValueError('Invalid MCP bearer configuration.')
        self.expected = ('Bearer ' + token).encode('ascii')

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            return await self.app(scope, receive, send)
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008})
        headers = scope.get('headers', [])
        auth = [v for k, v in headers if k.lower() == b'authorization']
        if len(auth) != 1 or not hmac.compare_digest(auth[0], self.expected):
            response = Response(status_code=401, headers={
                'WWW-Authenticate': 'Bearer realm="caldav-mcp"', 'Cache-Control': 'no-store'})
        elif any(k.lower() == b'origin' for k, _ in headers):
            response = Response(status_code=403)
        elif scope['path'] != '/mcp' or scope.get('query_string'):
            response = Response(status_code=404)
        elif scope['method'] != 'POST':
            response = Response(status_code=405, headers={'Allow': 'POST'})
        else:
            return await self.app(scope, receive, send)
        await response(scope, receive, send)
