import asyncio
import ipaddress
import json

import httpx
import pytest

from admin_ui import build_app
from connection import EndpointAddresses
from devices import Registry
from endpoint import Guard
import hub_setup
from hub_setup import HubSetup, SetupError
import settings
import smoke
from test_admin_ui import form_token, request

HUB = "https://hub.home.example"
SERVER = "pc-mcp-shed-lab"
PASSWORD = "fixture-admin-password"
KEY = "fixture-MCP-verification-key"
ENDPOINT = EndpointAddresses(
    "local-pc-mcp-shed", "172.30.32.1", ipaddress.IPv4Interface("192.168.10.8/24")
)
REGISTER = {"hub": HUB, "server": SERVER, "connection": "internal", "username": "admin", "password": PASSWORD}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    reg = Registry(tmp_path / "pc-mcp" / "devices.json")
    monkeypatch.setattr(settings, "DATA", tmp_path)
    monkeypatch.setattr(smoke, "REGISTRY", reg)
    monkeypatch.setattr(smoke, "supervisor_request", lambda: {"options": {"wol_lan_prefix": 24}})
    smoke.migrate_options({"wol_lan_prefix": 24})
    return reg


def test_fresh_bearer_persists_but_is_unique_between_installs(fresh, tmp_path):
    current = fresh.app_settings()
    assert len(current["hub_bearer"]) == 43
    assert current["shed_power"] == {"allow_wake": False, "allow_shutdown": False, "allow_sleep": False}
    assert current["onboarding"]["stage"] == "new"
    assert fresh.settings_path.stat().st_mode & 0o777 == 0o600
    smoke.migrate_options({"wol_lan_prefix": 24})
    assert Registry(fresh.path).app_settings() == current
    second = Registry(tmp_path / "other" / "devices.json")
    second.migrate_settings({}, fresh=True)
    assert second.app_settings()["hub_bearer"] != current["hub_bearer"]


def test_upgrading_alpha11_keeps_private_state_and_does_not_offer_registration(tmp_path, monkeypatch):
    reg = Registry(tmp_path / "pc-mcp" / "devices.json")
    reg.migrate_settings({"hub_bearer": "x" * 40, "allow_wake": True, "allow_shutdown": True})
    for path in (tmp_path / "status_ed25519", tmp_path / "known_hosts", reg.path.parent / "windows_ed25519"):
        path.write_bytes(b"fixture unchanged")
    reg.sync_legacy({})
    tracked = [reg.settings_path, reg.path, tmp_path / "status_ed25519",
               tmp_path / "known_hosts", reg.path.parent / "windows_ed25519"]
    original = {p: p.read_bytes() for p in tracked}
    monkeypatch.setattr(settings, "DATA", tmp_path)
    monkeypatch.setattr(smoke, "REGISTRY", reg)
    monkeypatch.setattr(smoke, "supervisor_request", lambda: {"options": {}})
    smoke.migrate_options({})
    assert {p: p.read_bytes() for p in tracked} == original
    app = build_app(reg, "", hub_setup=HubSetup(reg, ENDPOINT))
    html = request(app, path="/settings")[2]
    assert "Registreren bij MCPHub" not in html and "Hubgeheim tonen" in html
    assert "x" * 40 not in html


def test_manual_details_and_explicit_reveal_are_ingress_only(fresh):
    app = build_app(fresh, "", hub_setup=HubSetup(fresh, ENDPOINT))
    secret = fresh.app_settings()["hub_bearer"]
    _, _, html = request(app, path="/settings")
    assert ENDPOINT.internal_url in html
    assert "http://192.168.10.8:18796/mcp" in html
    assert "streamable-http" in html
    assert "Registreren bij MCPHub" in html
    assert secret not in html
    csrf = form_token(app, "", path="/settings")
    assert request(app, "POST", path="/settings/reveal", params={"csrf": csrf})[0] == 403
    reveal = request(app, path="/settings")[2].split('action="./settings/reveal"')[1]
    import re
    token = re.search(r'name="csrf" value="([^"]+)', reveal)[1]
    body = {"csrf": token}
    assert request(app, "POST", path="/settings/reveal", params=body, user=b"other")[0] == 403
    status, headers, revealed = request(app, "POST", path="/settings/reveal", params=body)
    assert status == 200 and headers[b"cache-control"] == b"no-store"
    assert f'readonly value="{secret}"' in revealed
    assert secret not in request(app, path="/settings")[2]


def hub(fresh, *, servers=(), login_status=200, network_at=None, post_status=200):
    requests = []

    async def dispatch(req):
        requests.append((req.method, req.url.path, dict(req.headers), json.loads(req.content or "{}")))
        if network_at == req.url.path and req.method == "POST":
            raise httpx.ConnectError("fixture failure", request=req)
        if req.url.path == "/api/auth/login":
            return httpx.Response(login_status, json={"success": login_status == 200,
                                  "token": "fixture-jwt-auth-token", "user": {"isAdmin": True}})
        if req.method == "GET":
            return httpx.Response(200, json={"success": True, "data": list(servers)})
        return httpx.Response(post_status, json={"success": post_status == 200})

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(dispatch), **kwargs)

    return HubSetup(fresh, ENDPOINT, client_factory=client), requests


def test_registration_uses_official_api_and_persists_no_hub_credentials(fresh):
    setup, requests = hub(fresh)
    asyncio.run(setup.register(REGISTER))
    assert [(method, path) for method, path, _, _ in requests] == [
        ("POST", "/api/auth/login"), ("GET", "/api/servers"), ("POST", "/api/servers"),
    ]
    assert requests[0][3] == {"username": "admin", "password": PASSWORD}
    assert requests[1][2]["x-auth-token"] == "fixture-jwt-auth-token"
    assert requests[-1][3] == {"name": SERVER, "config": {
        "type": "streamable-http", "url": ENDPOINT.internal_url,
        "headers": {"Authorization": f'Bearer {fresh.app_settings()["hub_bearer"]}'},
    }}
    assert setup.state()["stage"] == "pending"
    assert PASSWORD not in fresh.settings_path.read_text()
    assert "fixture-jwt" not in fresh.settings_path.read_text()
    with pytest.raises(SetupError, match="niet beschikbaar"):
        asyncio.run(setup.register(REGISTER))
    assert len(requests) == 3


@pytest.mark.parametrize("existing", [
    {"name": SERVER, "config": {"url": "http://unrelated.example/mcp"}},
    {"name": "another-name", "config": {"url": "http://172.30.32.1:18796/mcp"}},
])
def test_existing_servers_are_never_modified(fresh, existing):
    setup, requests = hub(fresh, servers=[existing])
    with pytest.raises(SetupError, match="bestaat al"):
        asyncio.run(setup.register(REGISTER))
    assert [(method, path) for method, path, _, _ in requests] == [
        ("POST", "/api/auth/login"), ("GET", "/api/servers"),
    ]
    assert setup.state()["stage"] == "new"


def test_invalid_authentication_leaves_registration_available(fresh):
    setup, requests = hub(fresh, login_status=401)
    with pytest.raises(SetupError, match="authenticatie"):
        asyncio.run(setup.register(REGISTER))
    assert len(requests) == 1
    assert setup.state()["stage"] == "new"


@pytest.mark.parametrize("path,stage,total", [
    ("/api/auth/login", "new", 1),
    ("/api/servers", "pending", 3),
])
def test_network_failure_does_not_retry_a_registration(fresh, path, stage, total):
    setup, requests = hub(fresh, network_at=path)
    with pytest.raises(SetupError):
        asyncio.run(setup.register(REGISTER))
    assert len(requests) == total
    assert setup.state()["stage"] == stage
    if stage == "pending":
        with pytest.raises(SetupError):
            asyncio.run(setup.register(REGISTER))
        assert len(requests) == total


def test_restart_requires_current_installation_proof_and_locks_registration_permanently(fresh, monkeypatch):
    setup, requests = hub(fresh)
    asyncio.run(setup.register(REGISTER))
    with pytest.raises(SetupError, match="Herstart"):
        asyncio.run(setup.verify(KEY))

    boot = "second-boot"
    monkeypatch.setattr(hub_setup, "BOOT_ID", boot)
    reloaded = HubSetup(Registry(fresh.path), ENDPOINT)

    async def old_response(base, server, token, **kwargs):
        assert (base, server, token) == (HUB, SERVER, KEY)
        return {"installation": reloaded.state()["id"], "boot": "previous-boot"}

    monkeypatch.setattr(hub_setup, "call_status", old_response)
    with pytest.raises(SetupError, match="eerdere appstart"):
        asyncio.run(reloaded.verify(KEY))
    assert reloaded.state()["stage"] == "pending"

    async def verified(*args, **kwargs):
        return {"installation": reloaded.state()["id"], "boot": boot}

    monkeypatch.setattr(hub_setup, "call_status", verified)
    asyncio.run(reloaded.verify(KEY))
    assert reloaded.state()["stage"] == "complete"
    assert KEY not in fresh.settings_path.read_text()
    app = build_app(fresh, "", hub_setup=reloaded)
    assert "Registreren bij MCPHub" not in request(app, path="/settings")[2]
    with pytest.raises(SetupError):
        asyncio.run(reloaded.register(REGISTER))

    async def network_error(*args, **kwargs):
        raise SetupError("Netwerkfout")

    monkeypatch.setattr(hub_setup, "call_status", network_error)
    with pytest.raises(SetupError, match="Netwerkfout"):
        asyncio.run(reloaded.verify(KEY))
    assert reloaded.state()["stage"] == "complete"
    assert len(requests) == 3


def test_manual_pairing_and_remote_hub_transport_policy(fresh):
    setup = HubSetup(fresh, ENDPOINT)
    setup.manual({"hub": HUB, "server": SERVER})
    assert setup.state()["stage"] == "pending"
    assert hub_setup.hub_url("http://abcd1234-mcphub:3000") == "http://abcd1234-mcphub:3000"
    with pytest.raises(SetupError, match="HTTPS"):
        hub_setup.hub_url("http://192.168.10.9:3000")
    with pytest.raises(SetupError):
        hub_setup.hub_url("https://user:pass@hub.home.example/path")


def test_lan_requires_enablement_and_restricts_requests_to_its_subnet():
    async def ok(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    guard = Guard(ok, KEY, network=ipaddress.IPv4Network("192.168.10.0/24"))

    async def check():
        for peer, expected in (("192.168.10.40", 204), ("192.168.11.40", 403)):
            transport = httpx.ASGITransport(app=guard, client=(peer, 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ha.test") as client:
                result = await client.post("/mcp", headers={"Authorization": f"Bearer {KEY}"})
                assert result.status_code == expected
        assert "192.168.10.8:18796" not in ENDPOINT.allowed_hosts

    asyncio.run(check())


def test_duplicate_endpoint_is_detected_in_official_server_details(fresh):
    calls = []

    async def dispatch(req):
        calls.append((req.method, req.url.path))
        if req.url.path == "/api/auth/login":
            return httpx.Response(200, json={"success": True, "token": "fixture-long-jwt-token",
                                            "user": {"isAdmin": True}})
        if req.url.path == "/api/servers":
            return httpx.Response(200, json={"success": True, "data": [
                {"name": "same-endpoint", "config": {"type": "streamable-http"}}
            ]})
        if req.url.path == "/api/servers/same-endpoint":
            return httpx.Response(200, json={"success": True, "data": {
                "name": "same-endpoint", "config": {"url": ENDPOINT.internal_url}
            }})
        pytest.fail("A duplicate must not cause a mutation")

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(dispatch), **kwargs)

    setup = HubSetup(fresh, ENDPOINT, client_factory=client)
    with pytest.raises(SetupError, match="MCP-URL bestaat al"):
        asyncio.run(setup.register(REGISTER))
    assert calls == [("POST", "/api/auth/login"), ("GET", "/api/servers"),
                     ("GET", "/api/servers/same-endpoint")]


def test_addresses_follow_supervisor_hostname_and_valid_lan_route(monkeypatch):
    address = ipaddress.IPv4Interface("192.168.10.8/24")
    monkeypatch.setattr("connection.lan_interface", lambda: address)
    detected = EndpointAddresses.from_supervisor({
        "hostname": "1234abcd-pc-mcp-shed", "ip_address": "172.30.32.1",
    }, enable_lan=True)
    assert detected.internal_url == "http://1234abcd-pc-mcp-shed:18796/mcp"
    assert detected.lan_url == "http://192.168.10.8:18796/mcp"
    assert "1234abcd-pc-mcp-shed.local.hass.io:18796" in detected.allowed_hosts
    assert "192.168.10.8:18796" in detected.allowed_hosts

    class BusySocket:
        def setsockopt(self, *args):
            pass

        def bind(self, addr):
            raise OSError("address is in use")

        def close(self):
            pass

    monkeypatch.setattr("connection.socket.socket", lambda *args: BusySocket())
    unavailable, sock = detected.reserve_lan()
    assert sock is None and not unavailable.lan_active
    assert "192.168.10.8:18796" not in unavailable.allowed_hosts
