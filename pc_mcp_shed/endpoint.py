import hmac
import json
from pathlib import Path
import uvicorn
from status import app as mcp
from mcp.server.transport_security import TransportSecuritySettings

def bearer():
    try:
        raw = json.loads(Path("/data/options.json").read_text()).get("hub_bearer", "")
    except (OSError, ValueError):
        return ""
    return raw if isinstance(raw, str) and len(raw) >= 32 and raw.isascii() else ""

class Guard:
    def __init__(self, app, secret):
        self.app, self.expected = app, ("Bearer " + secret).encode()
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            if not hmac.compare_digest(headers.get(b"authorization", b""), self.expected):
                await send({"type":"http.response.start","status":401,
                            "headers":[(b"www-authenticate",b"Bearer")]})
                await send({"type":"http.response.body","body":b"Unauthorized"})
                return
        await self.app(scope, receive, send)

async def serve():
    key = bearer()
    if not key:
        print("MCPHUB_ENDPOINT_DISABLED_NO_BEARER", flush=True)
        return
    mcp.settings.stateless_http = True
    mcp.settings.json_response = True
    # Internal Supervisor bridge only; do not bind the Wi-Fi address.
    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=["172.30.32.1:18796"], allowed_origins=[])
    guarded = Guard(mcp.streamable_http_app(), key)
    server = uvicorn.Server(uvicorn.Config(guarded, host="172.30.32.1", port=18796,
                                          access_log=False, log_level="warning"))
    await server.serve()
