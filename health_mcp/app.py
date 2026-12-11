"""Two upstream LoopData reads; no other business providers or gateway auth."""
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from health_mcp.providers.loopdata.tools import register
from security import BearerBoundary, PORT
from addon_logs import LoggedApplication, observe_tools
from log_ui import LogUI


def build_app(token, hostname, logs=None):
    mcp = MCPServer('Health MCP', version='0.1.0-alpha.1')
    register(mcp)
    if {t.name for t in mcp._tool_manager.list_tools()} != {
            'loopdata_get_running_session', 'loopdata_list_running_sessions'}:
        raise ValueError('health_tools_unavailable')
    if logs is not None:
        observe_tools(mcp, logs)
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=65536,
        host='0.0.0.0', transport_security=TransportSecuritySettings(
            allowed_hosts=[hostname, f'{hostname}:{PORT}'], allowed_origins=[]))
    secured = BearerBoundary(app, token)
    if logs is not None:
        secured = LoggedApplication(secured, LogUI(logs), logs)
    return secured, mcp
