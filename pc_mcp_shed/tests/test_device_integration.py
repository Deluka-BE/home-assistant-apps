import asyncio
import base64
import json
from pathlib import Path
import sys

import httpx
import pytest
from mcp.server.transport_security import TransportSecuritySettings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import endpoint
import status
import windows_transport as win
from devices import Registry

HOST_KEY = "ssh-ed25519 " + base64.b64encode(
    b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"x" * 32).decode()


def pc(ident="desktop", ipv4="192.168.0.29", enabled=False):
    return {"id": ident, "label": "Desktop", "kind": "windows", "ipv4": ipv4,
            "user": "pc_mcp", "host_key": HOST_KEY, "allow_shutdown": enabled}


@pytest.fixture
def reg(tmp_path, monkeypatch):
    registry = Registry(tmp_path / "private" / "devices.json")
    registry.sync_legacy({"shed_ipv4": "192.168.0.33", "hub_bearer": "never-stored",
                          "shed_ssh_user": "deluka", "allow_shutdown": True})
    monkeypatch.setattr(win, "REGISTRY", registry)
    monkeypatch.setattr(win, "LOCK", asyncio.Lock())
    return registry


def test_private_registry_persists_windows_and_preserves_legacy(reg):
    reg.save(pc(), create=True)
    reg.save(pc(ipv4="192.168.0.38", enabled=True), create=False)
    read = Registry(reg.path)
    assert [dev["id"] for dev in read.devices()] == ["shed", "desktop"]
    assert read.windows("desktop")["ipv4"] == "192.168.0.38"
    assert read.windows("desktop")["allow_shutdown"] is True
    assert "never-stored" not in reg.path.read_text()
    assert reg.path.stat().st_mode & 0o777 == 0o600
    reg.sync_legacy({"shed_ipv4": "192.168.0.33", "allow_shutdown": False})
    assert reg.devices()[0]["allow_shutdown"] is False
    assert reg.windows("desktop") == read.windows("desktop")


def test_upgrade_preserves_existing_shed_options_key_files_and_windows_registry(tmp_path, monkeypatch):
    import settings
    import smoke

    options = {
        "hub_bearer": "synthetic-bearer",
        "shed_ipv4": "192.168.99.33",
        "shed_ssh_user": "shed_fixture",
        "shed_host_key": HOST_KEY,
        "allow_wake": False,
        "allow_shutdown": True,
    }
    options_path = tmp_path / "options.json"
    options_path.write_text(json.dumps(options))
    shed_identity = tmp_path / "status_ed25519"
    shed_identity.write_bytes(b"synthetic existing Shed identity")
    shed_identity.chmod(0o600)
    monkeypatch.setattr(settings, "DATA", tmp_path)
    registry = Registry(tmp_path / "pc-mcp" / "devices.json")
    registry.save(pc(), create=True)
    windows_identity = registry.path.parent / "windows_ed25519"
    windows_identity.write_bytes(b"synthetic existing Windows identity")
    windows_identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text(settings.host_pin(HOST_KEY, options["shed_ipv4"]))
    known_hosts.chmod(0o600)
    tracked = [options_path, shed_identity, windows_identity, known_hosts]
    original = {path: (path.read_bytes(), path.stat().st_mode) for path in tracked}

    monkeypatch.setattr(smoke, "REGISTRY", registry)
    monkeypatch.setattr(smoke.status, "legacy_ready", False)
    monkeypatch.setattr(win, "REGISTRY", registry)
    monkeypatch.setattr(win, "IDENTITY", windows_identity)
    derived = []

    def derive_public_key(argv, **kwargs):
        assert argv[:3] == ["ssh-keygen", "-y", "-f"]
        derived.append(Path(argv[3]))
        return HOST_KEY

    def forbid_key_generation(*args, **kwargs):
        pytest.fail("A previously configured identity must be reused")

    monkeypatch.setattr(settings.subprocess, "check_output", derive_public_key)
    monkeypatch.setattr(settings.subprocess, "run", forbid_key_generation)

    async def listeners_reached(_addresses, *, lan_socket=None):
        return None

    async def admin_listener(identity, _addresses):
        assert identity == HOST_KEY

    class StopAfterStartup:
        async def wait(self):
            return None

    monkeypatch.setattr(smoke, "serve", listeners_reached)
    monkeypatch.setattr(smoke, "serve_admin", admin_listener)
    monkeypatch.setattr(smoke, "Event", StopAfterStartup)
    asyncio.run(smoke.main())

    assert smoke.status.legacy_ready
    assert derived == [shed_identity, windows_identity]
    assert settings.ssh_target() == "shed_fixture@192.168.99.33"
    assert settings.power_allowed("allow_shutdown")
    assert not settings.power_allowed("allow_wake")
    assert registry.windows("desktop")["user"] == "pc_mcp"
    assert "hub_bearer" not in registry.shed_config()
    assert {path: (path.read_bytes(), path.stat().st_mode) for path in tracked} == original


@pytest.mark.parametrize("item", [
    pc("shed"), pc("bad id"), pc(ipv4="8.8.8.8"), pc(ipv4="172.30.32.2"),
    pc(ipv4="192.168.0.33"), {**pc(), "host_key": "unverified"},
    {**pc(), "user": "-bad"}, {**pc(), "allow_shutdown": "true"},
])
def test_bad_input_never_changes_registry(reg, item):
    previous = reg.path.read_bytes()
    with pytest.raises(ValueError):
        reg.save(item, create=True)
    assert reg.path.read_bytes() == previous


def test_duplicate_and_stale_edit_do_not_write(reg):
    reg.save(pc(), create=True)
    snapshot = reg.path.read_bytes()
    for item, create in [(pc(), True), (pc("second"), True), (pc("absent", "192.168.0.81"), False)]:
        with pytest.raises(ValueError):
            reg.save(item, create=create)
        assert reg.path.read_bytes() == snapshot


def test_corrupt_storage_fails_closed_for_windows(reg, monkeypatch):
    reg.path.write_text("not JSON")
    async def forbidden(*args):
        pytest.fail("No SSH call may reach corrupt storage")
    monkeypatch.setattr(win, "invoke_windows", forbidden)
    assert asyncio.run(win.pc_device_shutdown("desktop")).outcome == "registry_unavailable"
    assert asyncio.run(win.pc_device_status("desktop")).outcome == "registry_unavailable"


@pytest.mark.parametrize("state,expected,calls", [
    ("missing", "unknown_device", []),
    ("disabled", "shutdown_disabled", []),
    ("unreachable", "blocked_status_not_verified", ["status"]),
    ("uncertain", "uncertain_do_not_retry", ["status", "poweroff-check", "poweroff"]),
    ("successful", "shutdown_requested", ["status", "poweroff-check", "poweroff"]),
])
def test_shutdown_dispatch_does_not_retry(reg, monkeypatch, state, expected, calls):
    sent = []
    if state != "missing":
        reg.save(pc(enabled=state != "disabled"), create=True)
    async def exercise(device, action):
        assert device["id"] == "desktop" and device["ipv4"] == "192.168.0.29"
        sent.append(action)
        if action == "status" and state != "unreachable":
            return win.WireReply("online", "checked")
        if action == "poweroff-check":
            return win.WireFailure("receiver_check_unsupported")
        if action == "poweroff" and state == "successful":
            return win.WireReply("unknown", "shutdown_requested")
    monkeypatch.setattr(win, "invoke_windows", exercise)
    got = asyncio.run(win.pc_device_shutdown("desktop"))
    assert got.outcome == expected and got.host == "unknown"
    assert sent == calls


def test_pin_argv_and_fixed_protocol(reg, monkeypatch, tmp_path):
    identity = tmp_path / "faux_private"
    identity.touch()
    monkeypatch.setattr(win, "IDENTITY", identity)
    spawned = []

    async def fake_exec(*argv, **kw):
        assert argv[0:4] == ("/usr/bin/ssh", "-F", "/dev/null", "-T")
        assert argv[-2:] == ("pc_mcp@192.168.0.29", "status")
        assert "-oStrictHostKeyChecking=yes" in argv and "-oIdentityAgent=none" in argv
        pinfile, = [a.split("=", 1)[1] for a in argv if a.startswith("-oUserKnownHostsFile=")]
        assert Path(pinfile).read_text() == f"192.168.0.29 {HOST_KEY}\n"
        spawned.append(pinfile)

        class Fake:
            returncode = 0
            async def wait(self):
                return 0
        fake = Fake()
        fake.stdout = asyncio.StreamReader()
        fake.stdout.feed_data(b'{"device_id":"other","host":"online","outcome":"checked"}')
        fake.stdout.feed_eof()
        fake.stderr = asyncio.StreamReader()
        fake.stderr.feed_eof()
        return fake

    monkeypatch.setattr(win.asyncio, "create_subprocess_exec", fake_exec)
    assert asyncio.run(win.invoke_windows(pc("other"), "status")) == win.WireReply("online", "checked")
    assert len(spawned) == 1 and not Path(spawned[0]).exists()
    with pytest.raises(ValueError):
        asyncio.run(win.invoke_windows(pc("other"), "status;invalid"))
    assert len(spawned) == 1


def test_real_mcp_http_dispatch_with_mock_devices(reg, monkeypatch):
    reg.save(pc(enabled=True), create=True)
    calls = []
    async def fake_windows(device, op):
        calls.append((device["id"], op))
        if op == "poweroff-check":
            return win.WireReply("online", "shutdown_allowed")
        return (win.WireReply("online", "checked") if op == "status"
                else win.WireReply("unknown", "shutdown_requested"))
    monkeypatch.setattr(win, "invoke_windows", fake_windows)
    async def fake_shed():
        return status.Reply(host="online", vm="ready")
    monkeypatch.setattr(status, "status", fake_shed)
    monkeypatch.setattr(status.app.settings, "stateless_http", True)
    monkeypatch.setattr(status.app.settings, "json_response", True)
    monkeypatch.setattr(status.app.settings, "transport_security",
                        TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                  allowed_hosts=["172.30.32.1:18796"], allowed_origins=[]))
    monkeypatch.setattr(status.app, "_session_manager", None)
    asgi = status.app.streamable_http_app()
    secret = "x" * 32
    async def exercise():
        async with status.app.session_manager.run(), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=endpoint.Guard(asgi, secret)),
            base_url="http://172.30.32.1:18796",
            headers={"Accept": "application/json, text/event-stream"},
        ) as client:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            refused = await client.post("/mcp", json=request)
            assert refused.status_code == 401 and not calls
            client.headers["Authorization"] = "Bearer " + secret
            resp = await client.post("/mcp", json=request)
            assert resp.status_code == 200
            names = {tool["name"] for tool in resp.json()["result"]["tools"]}
            assert names == {"pc_devices", "pc_device_status", "pc_device_power",
                             "pc_device_work_status", "pc_mcp_link_status"}
            async def dispatch(name, **kwargs):
                response = await client.post("/mcp", json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": name, "arguments": kwargs}})
                assert response.status_code == 200
                result = response.json()["result"]
                assert not result.get("isError")
                return result["structuredContent"]
            assert (await dispatch("pc_device_status", device_id="shed"))["vm"] == "ready"
            assert (await dispatch("pc_device_status", device_id="desktop"))["host"] == "online"
            assert (await dispatch("pc_device_power", device_id="desktop", action="start"))["outcome"] == "not_supported"
            assert (await dispatch("pc_device_power", device_id="unregistered", action="shutdown"))["reason"] == "unknown_device"
            check = await dispatch("pc_device_power", device_id="desktop", action="shutdown", check_only=True)
            assert check["outcome"] == "ready" and check["action"] == "shutdown"
            assert ("desktop", "poweroff") not in calls
            outcome = await dispatch("pc_device_power", device_id="desktop", action="shutdown")
            assert outcome["outcome"] == "requested" and outcome["reason"] == "shutdown_requested"
            assert calls == [("desktop", op) for op in
                             ("status", "status", "poweroff-check", "status", "poweroff-check", "poweroff")]
    asyncio.run(exercise())


def test_shed_settings_use_internal_copy_but_old_gate_still_wins(tmp_path, monkeypatch):
    import settings
    monkeypatch.setattr(settings, "DATA", tmp_path)
    old = {"shed_ipv4": "192.168.0.33", "shed_ssh_user": "deluka", "allow_shutdown": True}
    opts = tmp_path / "options.json"
    opts.write_text(json.dumps(old))
    registry = Registry(tmp_path / "pc-mcp" / "devices.json")
    registry.sync_legacy(old)
    assert settings.ssh_target() == "deluka@192.168.0.33"
    assert settings.power_allowed("allow_shutdown")
    opts.write_text(json.dumps({**old, "allow_shutdown": False}))
    assert not settings.power_allowed("allow_shutdown")
    registry.path.write_text("invalid")
    assert settings.ssh_target() == "deluka@192.168.0.33"
    assert not settings.power_allowed("allow_shutdown")


@pytest.mark.parametrize("port", [62000, 64001, 65535, 8099, "64001", None, True])
def test_dynamic_ingress_uses_own_supervisor_info_only(monkeypatch, port):
    import smoke
    auth = "example-test-token"
    monkeypatch.setenv("SUPERVISOR_TOKEN", auth)
    seen = []
    class FakeResponse:
        status = 200
        def read(self, maximum):
            assert maximum == 65536
            return json.dumps({"data": {"ingress_port": port}}).encode()
    class FakeConnection:
        def __init__(self, host, timeout):
            assert host == "supervisor" and timeout == 5
        def request(self, method, path, headers):
            seen.append((method, path))
            assert headers == {"Authorization": f"Bearer {auth}"}
        def getresponse(self):
            return FakeResponse()
        def close(self):
            seen.append("closed")
    monkeypatch.setattr(smoke.http.client, "HTTPConnection", FakeConnection)
    if type(port) is int and 62000 <= port <= 65535:
        assert smoke.ingress_port() == port
    else:
        with pytest.raises(ValueError):
            smoke.ingress_port()
    assert seen == [("GET", "/addons/self/info"), "closed"]


@pytest.mark.parametrize("operation,rc,out,err,detail", [
    ("status", 64, b"", b"PC_MCP_UNSUPPORTED_COMMAND\n", "receiver_invalid_action"),
    ("poweroff", 65, b"", b"PC_MCP_POWEROFF_DISABLED\r\n", "receiver_disabled"),
    ("poweroff", 1, b"", b"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY", "receiver_uncertain"),
    ("status", 1, b"", b"arbitrary: private directory & PowerShell policy", "ssh_failed"),
    ("poweroff", 65, b'{"unexpected":1}', b"PC_MCP_POWEROFF_DISABLED", "ssh_failed"),
    ("status", 0, b"", b"", "response_invalid"),
    ("status", 0, b'{"device_id":"desktop","host":"online","outcome":"checked"}', b"unwanted", "response_invalid"),
    ("poweroff", 0, b'{"device_id":"desktop","host":"off","outcome":"shutdown_requested"}', b"", "response_invalid"),
])
def test_failure_classified_without_returning_remote_text(operation, rc, out, err, detail):
    result = win._classify(operation, rc, out, err)
    assert result == win.WireFailure(detail)


def test_native_success_wire_contract():
    assert win._classify("status", 0, b'{"device_id":"desktop","host":"online","outcome":"checked"}\r\n', b"") == win.WireReply("online", "checked")
    assert win._classify("poweroff", 0, b'{"device_id":"desktop","host":"unknown","outcome":"shutdown_requested"}\r\n', b"") == win.WireReply("unknown", "shutdown_requested")


@pytest.mark.parametrize("oversized", ["stdout", "stderr"])
def test_both_pipes_are_read_and_bounded(oversized):
    class Fake:
        async def wait(self):
            pytest.fail("Oversize must not be a normal return")
    async def simulate():
        proc = Fake()
        for name in ("stdout", "stderr"):
            stream = asyncio.StreamReader()
            setattr(proc, name, stream)
            if name == oversized:
                stream.feed_data(b"x" * (win.MAX_REPLY + 1))
            else:
                stream.feed_eof()
        with pytest.raises(win.ReplyTooLarge):
            await win._exchange(proc)
    asyncio.run(simulate())


@pytest.mark.parametrize("power_result,outcome", [
    (win.WireFailure("receiver_disabled"), "shutdown_disabled_on_windows"),
    (win.WireFailure("ssh_timeout"), "uncertain_do_not_retry"),
    (win.WireReply("unknown", "shutdown_requested"), "shutdown_requested"),
])
def test_only_overlapping_shutdown_request_is_blocked(reg, monkeypatch, power_result, outcome):
    reg.save(pc(enabled=True), create=True)
    calls = []

    async def exercise():
        power_started = asyncio.Event()
        release_power = asyncio.Event()

        async def fake(device, action):
            calls.append(action)
            if action == "status":
                return win.WireReply("online", "checked")
            if action == "poweroff-check":
                return win.WireReply("online", "shutdown_allowed")
            power_started.set()
            await release_power.wait()
            return power_result

        monkeypatch.setattr(win, "invoke_windows", fake)
        first = asyncio.create_task(win.pc_device_shutdown("desktop"))
        try:
            await asyncio.wait_for(power_started.wait(), timeout=1)
            overlapping = await win.pc_device_shutdown("desktop")
            assert overlapping.outcome == "shutdown_in_progress"
            assert calls == ["status", "poweroff-check", "poweroff"]
        finally:
            release_power.set()
            result = await first
        assert result.outcome == outcome and result.host == "unknown"
        assert calls == ["status", "poweroff-check", "poweroff"]

        second = await win.pc_device_shutdown("desktop")
        assert second.outcome == outcome and second.host == "unknown"
        assert calls == ["status", "poweroff-check", "poweroff"] * 2

    asyncio.run(exercise())


def test_windows_failure_code_is_kept_but_arbitrary_output_is_not():
    marker = b"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY "
    got = win._classify("poweroff", 1, b"", marker + b"launch_win32 1314\r\n")
    assert got == win.WireFailure("receiver_uncertain", win.WindowsDiagnostic(stage="launch_win32", code=1314))
    for raw, rc, action, msg in [
        (b"", 1, "status", b"launch_win32 1314"),
        (b"other text", 1, "poweroff", b"launch_win32 1314"),
        (b"", 65, "poweroff", b"launch_win32 1314"),
        (b"", 1, "poweroff", b"exit_code 2147483648"),
        (b"", 1, "poweroff", b"timeout 0\nuser-private-error"),
        (b"", 1, "poweroff", b"unknown_stage 5"),
    ]:
        r = win._classify(action, rc, raw, marker + msg)
        assert r == win.WireFailure("ssh_failed")


def test_windows_diagnostic_does_not_authorize_retry(reg, monkeypatch):
    reg.save(pc(enabled=True), create=True)
    calls = []
    async def fake(device, op):
        calls.append(op)
        if op == "status":
            return win.WireReply("online", "checked")
        if op == "poweroff-check":
            return win.WireReply("online", "shutdown_allowed")
        return win.WireFailure("receiver_uncertain", win.WindowsDiagnostic(stage="exit_code", code=5))
    monkeypatch.setattr(win, "invoke_windows", fake)
    async def exercise():
        first = await win.pc_device_shutdown("desktop")
        assert first.outcome == "uncertain_do_not_retry"
        assert first.windows_diagnostic.model_dump() == {"stage": "exit_code", "code": 5}
    asyncio.run(exercise())
    assert calls == ["status", "poweroff-check", "poweroff"]


def test_direct_windows_error_is_visible_but_never_means_off():
    r = win._classify("poweroff", 1, b"", b"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY shutdown_win32 21\r\n")
    assert r == win.WireFailure("receiver_uncertain", win.WindowsDiagnostic(stage="shutdown_win32", code=21))
    assert win._classify("status", 1, b"", b"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY shutdown_win32 21") == win.WireFailure("ssh_failed")

@pytest.mark.parametrize('ident', ['DESKTOP', 'Desktop', 'desktop-other', 'other', '', 'desktop;poweroff'])
def test_only_exact_desktop_id_can_shutdown(reg, monkeypatch, ident):
    if ident == 'other':
        reg.save(pc(ident, enabled=True), create=True)
    async def forbidden(*args):
        pytest.fail('Wrong device must never reach SSH')
    monkeypatch.setattr(win, 'invoke_windows', forbidden)
    assert asyncio.run(win.pc_device_shutdown(ident)).outcome == 'unknown_device'


@pytest.mark.parametrize('payload', [
    b'{"host":"online","outcome":"checked"}',
    b'{"device_id":"other","host":"online","outcome":"checked"}',
    b'{"device_id":"DESKTOP","host":"online","outcome":"checked"}',
])
def test_missing_or_wrong_wire_identity_is_rejected(payload):
    assert win._classify('status', 0, payload, b'') == win.WireFailure('response_invalid')


def test_wrong_receiver_machine_is_classified():
    assert win._classify('poweroff', 66, b'', b'PC_MCP_WRONG_DEVICE') == win.WireFailure('receiver_identity_mismatch')


def test_registry_change_during_preflight_blocks_shutdown(reg, monkeypatch):
    reg.save(pc(enabled=True), create=True)
    calls = []
    async def fake(device, action):
        calls.append(action)
        reg.save(pc(enabled=False), create=False)
        return win.WireReply('online', 'checked')
    monkeypatch.setattr(win, 'invoke_windows', fake)
    assert asyncio.run(win.pc_device_shutdown('desktop')).outcome == 'blocked_device_changed'
    assert calls == ['status']


def test_alpha5_attempt_file_does_not_block_explicit_request(reg, monkeypatch):
    reg.save(pc(enabled=True), create=True)
    receipt = reg.path.parent / "desktop-shutdown.attempt"
    receipt.write_text("synthetic previous attempt")
    calls = []

    async def fake(device, action):
        calls.append(action)
        if action == "status":
            return win.WireReply("online", "checked")
        if action == "poweroff-check":
            return win.WireReply("online", "shutdown_allowed")
        return win.WireReply("unknown", "shutdown_requested")

    monkeypatch.setattr(win, "invoke_windows", fake)
    result = asyncio.run(win.pc_device_shutdown("desktop"))
    assert result.outcome == "shutdown_requested"
    assert calls == ["status", "poweroff-check", "poweroff"]
    assert receipt.read_text() == "synthetic previous attempt"


def test_cancelled_shutdown_releases_lock_without_resending(reg, monkeypatch):
    reg.save(pc(enabled=True), create=True)
    calls = []

    async def fake(device, action):
        calls.append(action)
        if action == "status":
            return win.WireReply("online", "checked")
        if action == "poweroff-check":
            return win.WireReply("online", "shutdown_allowed")
        raise asyncio.CancelledError()

    monkeypatch.setattr(win, "invoke_windows", fake)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(win.pc_device_shutdown("desktop"))
    assert not win.LOCK.locked()
    assert calls == ["status", "poweroff-check", "poweroff"]


@pytest.mark.parametrize('action', ['status', 'poweroff'])
def test_ssh_timeout_closes_child_without_retry(reg, tmp_path, monkeypatch, action):
    identity = tmp_path / 'identity'
    identity.touch(mode=0o600)
    monkeypatch.setattr(win, 'IDENTITY', identity)
    calls = []
    class Child:
        returncode = None
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
        def kill(self):
            calls.append('kill')
            self.returncode = -9
        async def wait(self):
            return self.returncode
    async def spawn(*args, **kwargs):
        calls.append('spawn')
        return Child()
    real_wait = asyncio.wait_for
    async def short_wait(awaitable, timeout):
        assert timeout == (7 if action == 'status' else 15)
        return await real_wait(awaitable, .01)
    monkeypatch.setattr(win.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(win.asyncio, 'wait_for', short_wait)
    assert asyncio.run(win.invoke_windows(pc("desktop"), action)) == win.WireFailure('ssh_timeout')
    assert calls == ['spawn', 'kill']


def test_desktop_wire_response_cannot_impersonate_registry_alias():
    payload = b'{"device_id":"desktop","host":"online","outcome":"checked"}'
    assert win._classify('status', 0, payload, b'', 'other') == win.WireFailure('response_invalid')
