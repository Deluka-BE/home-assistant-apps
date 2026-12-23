import asyncio
import json
import re
from urllib.parse import urljoin

import httpx
import pytest

from devices import Registry
import endpoint
import migrate_alpha10
import settings
import smoke
from test_shed_config_migration import DESKTOP, HOST_KEY, SHED, boot, lab
from test_admin_ui import request
from windows_transport import pc_device_shutdown, pc_device_status
import windows_transport


INGRESS = "/api/hassio_ingress/test-panel"


def token(html):
    return re.search(r'name="csrf" value="([a-f0-9]{64})"', html)[1]


def supervisor(monkeypatch, options):
    calls = []

    class Response:
        status = 200

        def __init__(self, data):
            self.data = data

        def read(self, length):
            return json.dumps({"result": "ok", "data": self.data}).encode()[:length]

    class Supervisor:
        def __init__(self, host, timeout):
            assert host == "supervisor"
            assert timeout == 5

        def request(self, method, path, headers, body=None):
            assert headers["Authorization"] == "Bearer fixture-supervisor"
            calls.append((method, path))
            if method == "POST":
                assert path == "/addons/self/options"
                remaining = json.loads(body)["options"]
                assert remaining.keys().isdisjoint(smoke.MOVED_OPTIONS)
                assert type(remaining["wol_lan_prefix"]) is int
                assert headers["Content-Type"] == "application/json"
                options.clear()
                options.update(remaining)
            else:
                assert path == "/addons/self/info"
            self.response = Response({"ingress_port": 62400, "options": options.copy()})

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setenv("SUPERVISOR_TOKEN", "fixture-supervisor")
    monkeypatch.setattr(smoke.http.client, "HTTPConnection", Supervisor)
    return calls


@pytest.mark.parametrize("upgrade", [False, True])
def test_app_startup_and_settings_through_ha_ingress(lab, monkeypatch, capsys, upgrade):
    data, registry, defaults = lab
    previous = "fixture-" + "x" * 48
    replacement = "fixture-" + "z" * 48
    configured = defaults | ({
        "wol_mac": "02:00:00:00:00:01", "wol_source_ipv4": "192.168.99.4",
    } if upgrade else {})
    legacy = {"hub_bearer": previous, "allow_wake": True, "allow_shutdown": True}
    original_pin = data / "known_hosts"
    if upgrade:
        # Construct the files alpha.10 wrote while its permissions were active.
        registry.sync_legacy(configured | SHED | legacy)
        original_pin.write_text(settings.host_pin(HOST_KEY, SHED["shed_ipv4"]))
        registry.save(DESKTOP | {"allow_shutdown": True}, create=True)
    calls = supervisor(monkeypatch, defaults | configured | (legacy if upgrade else {}))
    monkeypatch.setattr(windows_transport, "REGISTRY", registry)
    boot(data, configured)
    expected_bearer = previous if upgrade else ""
    assert endpoint.bearer() == expected_bearer
    assert settings.power_allowed("allow_shutdown") is upgrade
    assert settings.power_allowed("allow_wake") is upgrade
    if upgrade:
        assert settings.ssh_target() == f'{SHED["shed_ssh_user"]}@{SHED["shed_ipv4"]}'
        assert original_pin.read_text() == settings.host_pin(HOST_KEY, SHED["shed_ipv4"])
        assert registry.windows("desktop")["allow_shutdown"] is True
        assert calls.count(("POST", "/addons/self/options")) == 1
    else:
        assert not original_pin.exists()
        assert all(method != "POST" for method, _ in calls)

    app = smoke.admin_app(HOST_KEY)

    async def proxy(scope, receive, send):
        assert scope["path"].startswith(f"{INGRESS}/")
        await app({
            **scope, "path": scope["path"][len(INGRESS):],
            "headers": [*scope["headers"], (b"x-remote-user-id", b"fixture-admin")],
            "client": ("172.30.32.2", 50000),
        }, receive, send)

    async def check_auth(secret):
        async def authenticated(scope, receive, send):
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        transport = httpx.ASGITransport(app=endpoint.Guard(authenticated, endpoint.bearer))
        async with httpx.AsyncClient(transport=transport, base_url="http://mcp.test") as hub:
            return (await hub.get("/mcp", headers={"Authorization": f"Bearer {secret}"})).status_code

    async def visit():
        transport = httpx.ASGITransport(app=proxy)
        async with httpx.AsyncClient(transport=transport, base_url="http://ha.test") as client:
            start = str((await client.get(f"{INGRESS}/")).url)
            home = await client.get(start)
            assert 'href="./settings"' in home.text
            assert 'href="?new=1"' in home.text
            assert ('action="./start"' in home.text) is upgrade
            assert ('action="./shutdown"' in home.text) is upgrade
            assert ('action="./test-status"' in home.text) is upgrade

            settings_url = urljoin(start, "./settings")
            response = await client.get(settings_url)
            assert response.status_code == 200 and 'type="password"' in response.text
            assert previous not in response.text
            assert 'name="hub_bearer" value=' not in response.text
            assert await check_auth(previous) == (204 if upgrade else 401)
            blank = await client.post(settings_url, data={"csrf": token(response.text), "hub_bearer": ""})
            assert blank.status_code == 303
            assert endpoint.bearer() == expected_bearer
            changed = await client.post(settings_url, data={"csrf": token(response.text), "hub_bearer": replacement})
            assert changed.status_code == 303
            reload = await client.get(urljoin(settings_url, changed.headers["Location"]))
            assert "Opgeslagen." in reload.text and replacement not in reload.text
            assert await check_auth(previous) == 401
            assert await check_auth(replacement) == 204

            first_step = await client.get(urljoin(start, "?new=1"))
            assert all(f'name="{key}"' in first_step.text for key in ("label", "kind", "connection"))
            params = {"new": "1", "label": "Kantoor", "kind": "windows", "connection": "openssh"}
            step = await client.get(start, params=params)
            form = {
                "csrf": token(step.text), "mode": "new", "id": "kantoor", "label": "Kantoor",
                "kind": "windows", "connection": "openssh", "ipv4": "192.168.99.42",
                "user": "pc_mcp", "host_key": HOST_KEY,
            }
            assert "allow_shutdown" not in step.text
            assert (await client.post(start, data=form | {"allow_shutdown": "yes"})).status_code == 400
            saved = await client.post(start, data=form)
            assert saved.status_code == 303
            assert "Kantoor" in (await client.get(urljoin(start, saved.headers["Location"]))).text
            params = {"new": "1", "label": "Lab-VM", "kind": "vm", "connection": "shed"}
            step = await client.get(start, params=params)
            assert 'name="allow_pause"' not in step.text and 'name="ipv4"' not in step.text
            vm = {"mode": "new", "id": "lab-vm", "csrf": token(step.text), "label": "Lab-VM",
                  "kind": "vm", "connection": "shed"}
            assert (await client.post(start, data=vm)).status_code == 303
            listing = await client.get(start)
            assert "Lab-VM" in listing.text
            vm_row = next(row for row in listing.text.split("<tr>") if "<td>Lab-VM</td>" in row)
            assert ('action="./test-status"' in vm_row) is upgrade
            assert "Afsluiten</button>" not in vm_row and "Pauzeren</button>" not in listing.text
            assert (await client.post(urljoin(start, "./shutdown"), data=vm)).status_code == 400

    asyncio.run(visit())

    async def forbidden(*args):
        pytest.fail("A denied request reached a transport")

    monkeypatch.setattr(windows_transport, "invoke_windows", forbidden)
    assert asyncio.run(pc_device_shutdown("kantoor")).outcome == "unknown_device"
    assert asyncio.run(pc_device_shutdown("lab-vm")).outcome == "unknown_device"

    async def vm_status():
        return smoke.status.Reply(host="online", vm="suspended")

    monkeypatch.setattr(windows_transport, "shed_status", vm_status)
    assert asyncio.run(pc_device_status("lab-vm")).vm == "suspended"
    assert registry.windows("kantoor")["allow_shutdown"] is False
    assert registry.app_settings()["hub_bearer"] == replacement
    assert registry.settings_path.stat().st_mode & 0o777 == 0o600
    boot(data, configured)
    assert Registry(registry.path).app_settings()["hub_bearer"] == replacement
    assert settings.power_allowed("allow_shutdown") is upgrade
    logs = capsys.readouterr()
    assert all(value not in logs.out + logs.err for value in (previous, replacement))


def test_rejected_supervisor_cleanup_can_retry_after_restart(lab, monkeypatch):
    data, registry, defaults = lab
    legacy = {"hub_bearer": "fixture-" + "p" * 48, "allow_wake": False, "allow_shutdown": True}
    registry.sync_legacy(legacy)
    seen = []

    def fail_or_retry(method="GET", resource="info", body=None):
        if method == "POST":
            seen.append(body)
            assert registry.app_settings()["hub_bearer"] == legacy["hub_bearer"]
            if len(seen) == 1:
                raise ValueError("Supervisor temporarily unavailable")
        return {"options": defaults | legacy}

    monkeypatch.setattr(smoke, "supervisor_request", fail_or_retry)
    boot(data, defaults)
    assert settings.power_allowed("allow_shutdown")
    boot(data, defaults)
    assert settings.power_allowed("allow_shutdown")
    assert seen == [{"options": defaults}, {"options": defaults}]


def test_resolved_snapshot_handles_supervisor_secret_reference(lab, monkeypatch, capsys):
    data, registry, defaults = lab
    effective = {"hub_bearer": "fixture-" + "r" * 48, "allow_wake": True, "allow_shutdown": False}
    registry.sync_legacy(effective)
    legacy = defaults | effective | {"hub_bearer": "!secret fixture_reference"}
    supervisor(monkeypatch, legacy)
    boot(data, defaults)
    assert registry.app_settings() is None
    assert not settings.power_allowed("allow_wake")

    (data / "options.json").write_text(json.dumps(defaults | effective))
    monkeypatch.setattr("sys.argv", ["migrate_alpha10.py", str(data)])
    migrate_alpha10.main()
    boot(data, defaults)
    assert settings.power_allowed("allow_wake")
    assert endpoint.bearer() == effective["hub_bearer"]
    assert legacy == defaults
    assert effective["hub_bearer"] not in capsys.readouterr().out


def test_ingress_refuses_power_after_permission_revocation(lab, monkeypatch):
    data, registry, defaults = lab
    legacy = {"allow_shutdown": True}
    registry.sync_legacy(SHED | legacy)
    supervisor(monkeypatch, defaults | SHED | legacy)
    boot(data, defaults | SHED)

    async def unexpected(*args):
        pytest.fail("A denied request reached the power callback")

    monkeypatch.setattr(smoke, "run_power_action", unexpected)
    app = smoke.admin_app(HOST_KEY)
    html = request(app)[2]
    action_token = re.search(r'action="./shutdown"><input type="hidden" name="csrf" value="([a-f0-9]{64})"', html)[1]
    form = request(app, query="edit=shed")[2]
    assert request(app, "POST", path="/shed-permissions", params={"csrf": token(form)})[0] == 303
    assert not settings.power_allowed("allow_shutdown")
    assert request(app, "POST", path="/shutdown", params={"csrf": action_token, "id": "shed"})[0] == 403
    monkeypatch.setattr(smoke.status, "invoke", unexpected)
    assert asyncio.run(smoke.status.shed_start()).outcome == "wake_disabled"
    assert asyncio.run(smoke.status.shed_shutdown()).outcome == "shutdown_disabled"


def test_shed_sleep_permission_survives_startup_and_uses_fixed_receiver(lab, monkeypatch):
    data, registry, defaults = lab
    configured = defaults | SHED
    supervisor(monkeypatch, configured.copy())
    boot(data, configured)
    original = registry.app_settings()
    original["shed_power"].pop("allow_sleep")
    registry.settings_path.write_text(json.dumps(original))

    commands = []
    receiver = {"manual_sleep": True}

    async def invoke(action):
        commands.append(action)
        if action == smoke.status.MANUAL_CAPABILITIES:
            answer = {"device_id": "shed", "protocol": 1, **receiver}
        elif action == smoke.status.WORK_STATUS:
            answer = {"sources": dict.fromkeys(smoke.status.WORK_SOURCES, "idle"),
                      "guided_blockers": [], "automatic_blockers": []}
        else:
            pytest.fail(f"Unexpected receiver command: {action}")
        return 0, json.dumps(answer).encode()

    monkeypatch.setattr(smoke.status, "invoke", invoke)
    app = smoke.admin_app(HOST_KEY)
    form = request(app, query="edit=shed")[2]
    checkbox = 'name="allow_sleep" value="yes"'
    assert checkbox + ">" in form
    assert "Slaapstand via PC MCP toestaan" in form

    def check_sleep():
        return asyncio.run(windows_transport.pc_device_power("shed", "sleep", check_only=True))

    assert check_sleep().reason == "sleep_disabled"
    assert not commands
    fields = {"csrf": token(form), "allow_sleep": "yes"}
    assert request(app, "POST", path="/shed-permissions", params=fields | {"allow_sleep": "true"})[0] == 400
    assert request(app, "POST", path="/shed-permissions", params=fields)[0] == 303
    assert check_sleep().outcome == "ready"
    assert commands == [smoke.status.MANUAL_CAPABILITIES, smoke.status.WORK_STATUS]

    boot(data, configured)
    app = smoke.admin_app(HOST_KEY)
    form = request(app, query="edit=shed")[2]
    assert checkbox + " checked>" in form
    assert check_sleep().outcome == "ready"
    receiver["manual_sleep"] = False
    assert check_sleep().reason == "not_available"
    assert request(app, "POST", path="/shed-permissions", params={"csrf": token(form)})[0] == 303
    commands.clear()
    boot(data, configured)
    assert check_sleep().reason == "sleep_disabled"
    assert not commands
    assert registry.app_settings() == original | {"shed_power": original["shed_power"] | {"allow_sleep": False}}
    assert settings.options()["shed_automatic_sleep"] is False
