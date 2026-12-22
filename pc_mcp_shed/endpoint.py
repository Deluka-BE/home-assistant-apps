import asyncio
from contextlib import nullcontext
import hmac
import ipaddress
import settings
from connection import EndpointAddresses, MCP_PATH, MCP_PORT
from devices import Registry
import uvicorn
from status import app as mcp
from hub_setup import BOOT_ID, TOOL
from mcp.types import ToolAnnotations
from mcp.server.transport_security import TransportSecuritySettings

def bearer():
    try:
        internal = Registry(settings.DATA / "pc-mcp" / "devices.json").app_settings()
        raw = internal["hub_bearer"] if internal is not None else ""
        return raw if len(raw) >= 32 and raw.isascii() else ""
    except (OSError, ValueError):
        return ""



@mcp.tool(name=TOOL, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def link_status() -> dict[str, str]:
    """Read the identity of this app and its current boot, without contacting any device."""
    try:
        registry = Registry(settings.DATA / "pc-mcp" / "devices.json")
        current = registry.app_settings() or {}
        setup = current.get("onboarding")
        if setup is not None:
            return {"installation": setup["id"], "boot": BOOT_ID}
    except (OSError, ValueError):
        pass
    return {"status": "ready"}

class Guard:
    def __init__(self, app, secret, *, network=None):
        self.app, self.secret = app, secret
        self.network = network
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if self.network is not None:
                try:
                    peer = ipaddress.ip_address(scope["client"][0])
                except (KeyError, TypeError, ValueError):
                    peer = None
                if peer is None or peer not in self.network:
                    await send({"type": "http.response.start", "status": 403, "headers": []})
                    await send({"type": "http.response.body", "body": b"Forbidden"})
                    return
            headers = dict(scope.get("headers", []))
            secret = self.secret() if callable(self.secret) else self.secret
            if not secret or not hmac.compare_digest(headers.get(b"authorization", b""), ("Bearer " + secret).encode()):
                await send({"type":"http.response.start","status":401,
                            "headers":[(b"www-authenticate",b"Bearer")]})
                await send({"type":"http.response.body","body":b"Unauthorized"})
                return
        await self.app(scope, receive, send)

async def serve(addresses=None, *, lan_socket=None):
    addresses = addresses or EndpointAddresses()
    mcp.settings.stateless_http = True
    mcp.settings.json_response = True
    mcp.settings.streamable_http_path = MCP_PATH
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=addresses.allowed_hosts, allowed_origins=[],
    )
    app = mcp.streamable_http_app()
    bindings = [(addresses.bridge, None, None)]
    if addresses.lan_active:
        bindings.append((str(addresses.lan.ip), addresses.lan.network, lan_socket))

    async def listen(host, network, reserved):
        config = uvicorn.Config(
            Guard(app, bearer, network=network), host=host, port=MCP_PORT, lifespan="off",
            access_log=False, proxy_headers=False, log_level="warning",
        )
        server = uvicorn.Server(config)
        server.capture_signals = nullcontext
        try:
            await server.serve(sockets=[reserved] if reserved is not None else None)
        except (OSError, SystemExit):
            print("PC_MCP_LAN_UNAVAILABLE" if network else "PC_MCP_ENDPOINT_UNAVAILABLE", flush=True)
        finally:
            if reserved is not None:
                reserved.close()

    # Both sockets share the same MCP session manager and one ASGI lifespan.
    async with mcp.session_manager.run():
        await asyncio.gather(*(listen(*binding) for binding in bindings))
