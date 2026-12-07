"""Internal HTTP only, verified by Supervisor before binding a listener."""
import hmac
import http.client
import json
import os
import re
from starlette.responses import Response

PORT = 8765


class NetworkError(ValueError):
    """Startup diagnostics containing only fixed messages."""


def require_internal_network():
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        raise NetworkError('Supervisor token is unavailable.')
    # Fixed host and path, direct socket, no proxies, redirects or retries.
    connection = http.client.HTTPConnection('supervisor', timeout=5)
    try:
        connection.request('GET', '/addons/self/info',
                           headers={'Authorization': 'Bearer ' + token})
        response = connection.getresponse()
        if response.status in (401, 403):
            raise NetworkError('Supervisor refused access to add-on information.')
        if response.status != 200:
            raise NetworkError('Supervisor did not return add-on information.')
        body = response.read(65537)
        if len(body) > 65536:
            raise NetworkError('Supervisor response is too large.')
        result = json.loads(body)
    except (OSError, http.client.HTTPException):
        raise NetworkError('Cannot reach the HAOS Supervisor.') from None
    except NetworkError:
        raise
    except ValueError:
        raise NetworkError('Supervisor returned invalid JSON.') from None
    finally:
        connection.close()

    if not isinstance(result, dict) or result.get('result') != 'ok':
        raise NetworkError('Supervisor did not confirm the add-on state.')
    info = result.get('data')
    if not isinstance(info, dict) or info.get('host_network') is not False:
        raise NetworkError('Supervisor did not confirm bridge networking.')
    network = info.get('network')
    if not isinstance(network, dict) or '8765/tcp' not in network:
        raise NetworkError('Supervisor did not report the port mapping for 8765/tcp.')
    if any(value is not None for value in network.values()):
        raise NetworkError('A host port is published. Clear the host port in the add-on Network settings.')
    hostname = info.get('hostname')
    if not isinstance(hostname, str) or not re.fullmatch(
            r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', hostname):
        raise NetworkError('Supervisor did not report a valid internal add-on hostname.')
    return hostname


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
