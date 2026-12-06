"""Independent seven-tool server; no Gateway or OAuth imports."""
import os
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from hevy_mcp.providers.calendar.config import Settings
from hevy_mcp.providers.calendar.tools import register
from security import BearerBoundary, PORT


def build_app(token, hostname):
    if Settings.from_env(os.environ) is None:
        raise ValueError('CalDAV settings are required.')
    mcp = MCPServer('iCloud CalDAV', version='0.1.0-alpha.1')
    register(mcp)
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=65536,
        host='0.0.0.0', transport_security=TransportSecuritySettings(
            allowed_hosts=[hostname, f'{hostname}:{PORT}'], allowed_origins=[]))
    return BearerBoundary(app, token), mcp
