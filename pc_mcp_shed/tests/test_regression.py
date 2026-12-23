import asyncio
import base64
import json
import os
import socket
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp.server.transport_security import TransportSecuritySettings

SHED_DIR = Path(__file__).resolve().parents[1]
if str(SHED_DIR) not in sys.path:
    sys.path.insert(0, str(SHED_DIR))

import endpoint
import settings
import status
from status import Reply

_REAL_CREATE_SUBPROCESS_EXEC = asyncio.create_subprocess_exec


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch):
    """Block every real SSH invocation and real outbound UDP/TCP socket action in all tests."""
    monkeypatch.setattr(status, "power_allowed", lambda _: True)
    monkeypatch.setattr(status, "ssh_target", lambda: "backup_reader@192.168.99.33")
    monkeypatch.setattr(status, "work_blockers", AsyncMock(return_value=[]))
    monkeypatch.setattr(status, "wol_mac", lambda: bytes.fromhex("001122334455"))
    monkeypatch.setattr(status, "wol_route", lambda: ("192.168.99.55", "192.168.99.255"))
    monkeypatch.setattr(status.wake_hold, "_duration", lambda: 1800)
    monkeypatch.setattr(status.wake_hold, "remember", lambda: None)
    real_exec = asyncio.create_subprocess_exec

    async def guarded_exec(program, *args, **kwargs):
        if "ssh" in os.path.basename(str(program)):
            raise AssertionError(f"Real SSH execution is forbidden in offline tests: {program} {args}")
        return await real_exec(program, *args, **kwargs)

    real_socket = socket.socket

    def forbidden_socket(family=socket.AF_INET, *args, **kwargs):
        if family != socket.AF_UNIX:
            raise AssertionError(f"Network socket creation is forbidden in offline tests (family={family})")
        return real_socket(family, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", guarded_exec)
    monkeypatch.setattr(socket, "socket", forbidden_socket)


class VirtualClock:
    """Deterministic virtual clock so 45.0/2.0/6.0/4.0 constants stay untouched while tests run instantly."""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def install_virtual_clock(monkeypatch) -> tuple[VirtualClock, list[float]]:
    clock = VirtualClock()
    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)
        clock.advance(delay)

    real_get_running_loop = asyncio.get_running_loop

    class LoopProxy:
        def __init__(self, loop):
            self._loop = loop

        def time(self) -> float:
            return clock.time()

        def __getattr__(self, name):
            return getattr(self._loop, name)

    monkeypatch.setattr(status.asyncio, "get_running_loop", lambda: LoopProxy(real_get_running_loop()))
    monkeypatch.setattr(status.asyncio, "sleep", fake_sleep)
    return clock, sleeps


def test_timeout_constants_untouched():
    assert status.WAKE_VERIFY_SECONDS == 45.0
    assert status.WAKE_POLL_SECONDS == 2.0
    assert status.WAKE_PROBE_SECONDS == 6.0


# --- settings.py & endpoint.py hygiene checks ---


def test_settings_safe_optional_string_stripping(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "DATA", tmp_path)

    class DummyUDPSocket:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def connect(self, addr):
            self.addr = addr

        def getsockname(self):
            return ("192.168.99.55", 54321)

    monkeypatch.setattr(settings.socket, "socket", lambda *a, **kw: DummyUDPSocket())

    # None or whitespace-only wol_source_ipv4 safely falls back to route lookup
    (tmp_path / "options.json").write_text(json.dumps({"shed_ipv4": "192.168.99.33", "wol_source_ipv4": None, "shed_host_key": "   "}))
    assert settings.wol_route() == ("192.168.99.55", "192.168.99.255")

    # Padded explicit wol_source_ipv4 is stripped and accepted
    (tmp_path / "options.json").write_text(json.dumps({"shed_ipv4": "192.168.99.33", "wol_source_ipv4": "  192.168.99.50 \n"}))
    assert settings.wol_route() == ("192.168.99.50", "192.168.99.255")

    # None or whitespace-only shed_host_key returns False cleanly without crashing in host_pin
    fake_priv = tmp_path / "status_ed25519"
    fake_priv.write_text("dummy")
    monkeypatch.setattr(
        settings.subprocess,
        "check_output",
        lambda *a, **kw: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey pc-mcp-shed\n",
    )
    (tmp_path / "options.json").write_text(json.dumps({"shed_host_key": None}))
    assert settings.prepare_identity() is False
    (tmp_path / "options.json").write_text(json.dumps({"shed_host_key": "   \t\n  "}))
    assert settings.prepare_identity() is False

    # Valid Ed25519 host key with surrounding whitespace is stripped and pinned
    raw_key = bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020") + (b"\x11" * 32)
    blob = base64.b64encode(raw_key).decode("ascii")
    (tmp_path / "options.json").write_text(json.dumps({"shed_ipv4": "192.168.99.33", "shed_ssh_user": "backup_reader", "shed_host_key": f"  ssh-ed25519 {blob}  \n"}))
    assert settings.prepare_identity() is True
    assert (tmp_path / "known_hosts").read_text() == f"192.168.99.33 ssh-ed25519 {blob}\n"


# --- 5(e): Inconsistent status JSON rejection ---


def test_inconsistent_status_unknown_host_ready_vm_rejected(monkeypatch):
    async def run():
        async def fake_invoke(action):
            assert action == "status"
            return 0, b'{"host":"unknown","vm":"ready"}'

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.status()
        assert res == Reply(host="unknown", vm="unknown", outcome="unknown")
        assert res.vm != "ready"

        # Also verify shed_status tool returns the rejected safe Reply
        tool_res = await status.shed_status()
        assert tool_res == Reply(host="unknown", vm="unknown", outcome="unknown")

    asyncio.run(run())


def test_status_valid_combinations_and_invalid_json(monkeypatch):
    async def run():
        payloads = [
            ((0, b'{"host":"online","vm":"ready"}'), Reply(host="online", vm="ready", outcome="checked")),
            ((0, b'{"host":"online","vm":"starting"}'), Reply(host="online", vm="starting", outcome="checked")),
            ((0, b'{"host":"unknown","vm":"off"}'), Reply(host="unknown", vm="off", outcome="checked")),
            ((0, b"not-json"), Reply(host="unknown", vm="unknown", outcome="unknown")),
            ((255, b'{"host":"online","vm":"ready"}'), Reply(host="unknown", vm="unknown", outcome="unknown")),
        ]
        for mocked, expected in payloads:
            async def fake_invoke(action, result=mocked):
                return result

            monkeypatch.setattr(status, "invoke", fake_invoke)
            assert await status.status() == expected

    asyncio.run(run())


# --- 5(a): verify_ready / shed_start online+starting transitions ---


@pytest.mark.parametrize(
    "probe_sequence,expected",
    [
        # online+starting followed by BOTH TimeoutError and unknown -> host_last_online_now_unconfirmed
        (
            [Reply(host="online", vm="starting"), TimeoutError(), Reply(outcome="unknown")],
            Reply(host="unknown", vm="unknown", outcome="host_last_online_now_unconfirmed"),
        ),
        # online+starting followed ONLY by TimeoutError -> host_last_online_now_unconfirmed
        (
            [Reply(host="online", vm="starting"), TimeoutError()],
            Reply(host="unknown", vm="unknown", outcome="host_last_online_now_unconfirmed"),
        ),
        # online+starting followed ONLY by unknown -> host_last_online_now_unconfirmed
        (
            [Reply(host="online", vm="starting"), Reply(outcome="unknown")],
            Reply(host="unknown", vm="unknown", outcome="host_last_online_now_unconfirmed"),
        ),
        # online+starting until deadline without failing probe -> host_online_vm_not_ready
        (
            [Reply(host="online", vm="starting")],
            Reply(host="online", vm="starting", outcome="host_online_vm_not_ready"),
        ),
    ],
)
def test_verify_ready_and_shed_start_online_starting_outcomes(monkeypatch, probe_sequence, expected):
    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        idx = 0

        async def fake_status():
            nonlocal idx
            # Initial status in shed_start returns online+starting; subsequent probes follow probe_sequence
            if idx == 0:
                idx += 1
                clock.advance(0.2)
                return Reply(host="online", vm="starting")
            item = probe_sequence[min(idx - 1, len(probe_sequence) - 1)]
            idx += 1
            if isinstance(item, TimeoutError):
                clock.advance(status.WAKE_PROBE_SECONDS)
                raise TimeoutError
            clock.advance(0.5)
            return item.model_copy()

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        result = await status.shed_start()
        assert result == expected
        assert result.vm != "ready"
        assert wake_calls == 0

    asyncio.run(run())


def test_shed_start_offline_then_online_starting_then_timeout_or_unknown(monkeypatch):
    """Also verifies last_online recorded during probe loop (after offline initial + 1x WoL) is preserved."""

    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        seq = [
            Reply(outcome="unknown"),  # initial offline -> wake_sent=True
            TimeoutError(),
            Reply(host="online", vm="starting"),  # sets last_online inside loop
            TimeoutError(),
            Reply(outcome="unknown"),
        ]
        idx = 0

        async def fake_status():
            nonlocal idx
            item = seq[min(idx, len(seq) - 1)]
            idx += 1
            if isinstance(item, TimeoutError):
                clock.advance(status.WAKE_PROBE_SECONDS)
                raise TimeoutError
            clock.advance(2.0)
            return item.model_copy()

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        res = await status.shed_start()
        assert res == Reply(host="unknown", vm="unknown", outcome="host_last_online_now_unconfirmed")
        assert wake_calls == 1

    asyncio.run(run())


# --- 5(b): No successful online probe -> wake_sent_no_status_after_45s / status_not_verified ---


@pytest.mark.parametrize(
    "wake_sent,expected_outcome",
    [
        (True, "wake_sent_no_status_after_45s"),
        (False, "status_not_verified"),
    ],
)
def test_verify_ready_no_successful_online_probe(monkeypatch, wake_sent, expected_outcome):
    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        step = 0

        async def fake_status():
            nonlocal step
            step += 1
            if step % 2 == 1:
                clock.advance(status.WAKE_PROBE_SECONDS)
                raise TimeoutError
            clock.advance(0.5)
            return Reply(outcome="unknown")

        monkeypatch.setattr(status, "status", fake_status)
        res = await status.verify_ready(Reply(outcome="unknown"), wake_sent=wake_sent)
        assert res == Reply(host="unknown", vm="unknown", outcome=expected_outcome)

    asyncio.run(run())


def test_shed_start_offline_never_responds_after_wake(monkeypatch):
    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        async def fake_status():
            clock.advance(status.WAKE_PROBE_SECONDS)
            raise TimeoutError

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        res = await status.shed_start()
        assert res == Reply(host="unknown", vm="unknown", outcome="wake_sent_no_status_after_45s")
        assert wake_calls == 1

    asyncio.run(run())


# --- 5(c): Late ready after offline -> 1x WoL -> TimeoutError / unknown / online+starting -> online+ready ---


def test_shed_start_late_ready_sends_wake_once(monkeypatch):
    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        events = [
            Reply(outcome="unknown"),  # initial check: offline -> triggers 1x WoL
            TimeoutError(),  # probe 1: timeout
            Reply(outcome="unknown"),  # probe 2: unknown
            Reply(host="online", vm="starting"),  # probe 3: host online, VM starting
            TimeoutError(),  # probe 4: transient timeout while booting
            Reply(host="online", vm="starting"),  # probe 5: still starting near deadline
            Reply(host="online", vm="ready"),  # probe 6: late online+ready before 45s deadline
        ]
        calls = 0

        async def fake_status():
            nonlocal calls
            item = events[min(calls, len(events) - 1)]
            calls += 1
            if isinstance(item, TimeoutError):
                clock.advance(status.WAKE_PROBE_SECONDS)
                raise TimeoutError
            # Advance clock so final ready occurs late (~38s into the 45s window)
            clock.advance(4.0)
            return item.model_copy()

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        res = await status.shed_start()
        assert res == Reply(host="online", vm="ready", outcome="wake_verified_ready")
        assert wake_calls == 1
        assert calls == len(events)

    asyncio.run(run())


# --- 5(d): Already ready without second WoL (initial online+ready AND initial online+starting -> online+ready) ---


def test_shed_start_already_ready_initial_online_ready_no_wol(monkeypatch):
    async def run():
        clock, sleeps = install_virtual_clock(monkeypatch)
        wake_calls = 0
        status_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        async def fake_status():
            nonlocal status_calls
            status_calls += 1
            clock.advance(0.1)
            return Reply(host="online", vm="ready")

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        res = await status.shed_start()
        assert res == Reply(host="online", vm="ready", outcome="already_ready")
        assert wake_calls == 0
        assert status_calls == 1
        assert sleeps == []

    asyncio.run(run())


def test_shed_start_initial_online_starting_then_ready_no_wol(monkeypatch):
    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0
        sequence = [
            Reply(host="online", vm="starting"),  # initial check: host already online -> no WoL
            Reply(host="online", vm="starting"),  # probe 1
            Reply(host="online", vm="ready"),  # probe 2 -> becomes ready
        ]
        idx = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        async def fake_status():
            nonlocal idx
            item = sequence[min(idx, len(sequence) - 1)]
            idx += 1
            clock.advance(0.5)
            return item.model_copy()

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "status", fake_status)

        res = await status.shed_start()
        assert res == Reply(host="online", vm="ready", outcome="already_ready")
        assert wake_calls == 0
        assert idx == 3

    asyncio.run(run())


def test_shed_start_inconsistent_unknown_ready_never_counts_as_ready(monkeypatch):
    """Combines 5(e) with shed_start/verify_ready: {"host":"unknown","vm":"ready"} never yields ready."""

    async def run():
        clock, _ = install_virtual_clock(monkeypatch)
        wake_calls = 0

        def fake_wake():
            nonlocal wake_calls
            wake_calls += 1

        async def fake_invoke(action):
            clock.advance(4.0)
            return 0, b'{"host":"unknown","vm":"ready"}'

        monkeypatch.setattr(status, "send_wake", fake_wake)
        monkeypatch.setattr(status, "invoke", fake_invoke)

        res = await status.shed_start()
        assert res == Reply(host="unknown", vm="unknown", outcome="wake_sent_no_status_after_45s")
        assert res.vm != "ready"
        assert wake_calls == 1

        # Direct verify_ready defense-in-depth even if an inconsistent Reply object were constructed directly
        direct = await status.verify_ready(Reply(host="unknown", vm="ready"), wake_sent=False)
        assert direct == Reply(host="unknown", vm="unknown", outcome="status_not_verified")
        assert direct.vm != "ready"

    asyncio.run(run())


# --- 5(f): Uncertain shutdown -> exact 1 poweroff attempt, uncertain_do_not_retry ---


@pytest.mark.parametrize(
    "poweroff_return",
    [
        (255, b""),  # invoke("poweroff") TimeoutError returns (255, b"")
        (0, b""),  # rc=0 with empty stdout
        (0, b"unexpected-output"),  # rc=0 with unexpected stdout
    ],
)
def test_shed_shutdown_uncertain_single_attempt_no_retry(monkeypatch, poweroff_return):
    async def run():
        actions: list[str] = []

        async def fake_invoke(action):
            actions.append(action)
            if action == "status":
                return 0, b'{"host":"online","vm":"ready"}'
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                return poweroff_return
            raise AssertionError(f"Unexpected action: {action}")

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert actions.count("poweroff") == 1
        assert res == Reply(host="unknown", vm="unknown", outcome="uncertain_do_not_retry")
        assert res.vm != "off"
        assert "host_shutdown_requested" not in res.outcome

    asyncio.run(run())


def _install_local_ssh_subprocess(monkeypatch, real_create_subprocess_exec):
    """Patches /usr/bin/ssh in asyncio.create_subprocess_exec to isolated local Python no-op subprocesses."""
    actions: list[str] = []
    poweroff_procs: list[asyncio.subprocess.Process] = []
    poweroff_started = asyncio.Event()

    async def fake_exec(program, *args, **kwargs):
        assert program == "/usr/bin/ssh", f"Expected /usr/bin/ssh, got {program}"
        action = args[-1]
        actions.append(action)
        if action == "status":
            script = 'import sys; sys.stdout.write(\'{"host":"online","vm":"ready"}\\n\')'
        elif action == "poweroff-check":
            script = 'import sys; sys.stdout.write("poweroff-approved\\n")'
        elif action == "poweroff":
            script = "import time; time.sleep(30)"
        else:
            raise AssertionError(f"Unexpected ssh action: {action}")

        proc = await real_create_subprocess_exec(sys.executable, "-c", script, **kwargs)
        if action == "poweroff":
            poweroff_procs.append(proc)
            poweroff_started.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return actions, poweroff_procs, poweroff_started


@pytest.fixture
def real_create_subprocess_exec():
    return _REAL_CREATE_SUBPROCESS_EXEC


def test_shed_shutdown_poweroff_subprocess_timeout_kills_child_and_does_not_retry(
    monkeypatch, real_create_subprocess_exec
):
    async def run():
        actions, poweroff_procs, _ = _install_local_ssh_subprocess(monkeypatch, real_create_subprocess_exec)
        real_wait_for = asyncio.wait_for

        async def fast_poweroff_timeout(awaitable, timeout):
            # Verify status.py passes the untouched 330s timeout for poweroff and 24s for others
            assert timeout in (330, 24)
            effective = 0.15 if timeout == 330 else timeout
            return await real_wait_for(awaitable, effective)

        monkeypatch.setattr(status.asyncio, "wait_for", fast_poweroff_timeout)

        res = await status.shed_shutdown()
        assert res == Reply(host="unknown", vm="unknown", outcome="uncertain_do_not_retry")
        assert actions == ["status", "poweroff-check", "poweroff"]
        assert len(poweroff_procs) == 1
        proc = poweroff_procs[0]
        assert proc.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(proc.pid, 0)
        assert not status.lock.locked()

    asyncio.run(run())


# --- 5(g): Cancelled shutdown (direct AND via ASGI Guard(mcp.streamable_http_app(), secret)) ---


def test_cancelled_shutdown_direct_kills_reaps_child_and_releases_lock(
    monkeypatch, real_create_subprocess_exec
):
    async def run():
        actions, poweroff_procs, poweroff_started = _install_local_ssh_subprocess(
            monkeypatch, real_create_subprocess_exec
        )

        task = asyncio.create_task(status.shed_shutdown())
        await asyncio.wait_for(poweroff_started.wait(), 5.0)

        assert status.lock.locked()
        assert len(poweroff_procs) == 1
        proc = poweroff_procs[0]
        assert proc.returncode is None

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Child process killed & reaped (no zombie), no second poweroff, lock released
        assert proc.returncode is not None and proc.returncode != 0
        with pytest.raises(ProcessLookupError):
            os.kill(proc.pid, 0)
        assert actions.count("poweroff") == 1
        assert not status.lock.locked()

    asyncio.run(run())


def test_cancelled_shutdown_via_asgi_guard_endpoint_kills_reaps_child_and_releases_lock(
    monkeypatch, real_create_subprocess_exec
):
    async def run():
        actions, poweroff_procs, poweroff_started = _install_local_ssh_subprocess(
            monkeypatch, real_create_subprocess_exec
        )
        secret = "a" * 36

        mcp = status.app
        mcp.settings.stateless_http = True
        mcp.settings.json_response = True
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["172.30.32.1:18796"],
            allowed_origins=[],
        )
        mcp._session_manager = None
        starlette_app = mcp.streamable_http_app()
        guarded = endpoint.Guard(starlette_app, secret)

        # Quick check: unauthorized request is blocked with 401 before touching MCP/SSH
        unauth_sent: list[dict] = []

        async def unauth_receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def unauth_send(msg):
            unauth_sent.append(msg)

        await guarded(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/mcp",
                "raw_path": b"/mcp",
                "query_string": b"",
                "headers": [(b"host", b"172.30.32.1:18796"), (b"authorization", b"Bearer wrong")],
            },
            unauth_receive,
            unauth_send,
        )
        assert unauth_sent[0]["status"] == 401
        assert actions == []

        # Authorized ASGI call to shed_shutdown, cancelled mid-poweroff
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "pc_device_power", "arguments": {"device_id": "shed", "action": "shutdown"}},
            }
        ).encode("utf-8")

        sent_messages: list[dict] = []
        body_delivered = False
        disconnect_gate = asyncio.Event()

        async def receive():
            nonlocal body_delivered
            if not body_delivered:
                body_delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect_gate.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent_messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [
                (b"host", b"172.30.32.1:18796"),
                (b"authorization", f"Bearer {secret}".encode("ascii")),
                (b"content-type", b"application/json"),
                (b"accept", b"application/json, text/event-stream"),
            ],
        }

        try:
            async with starlette_app.router.lifespan_context(starlette_app):
                req_task = asyncio.create_task(guarded(scope, receive, send))
                await asyncio.wait_for(poweroff_started.wait(), 5.0)

                assert status.lock.locked()
                assert len(poweroff_procs) == 1
                proc = poweroff_procs[0]
                assert proc.returncode is None

                # Simulate ASGI client cancellation (CancelledError) during poweroff
                req_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await req_task

                # Wait briefly for StreamableHTTPSessionManager's server task to finish cancelling tool handler
                deadline = asyncio.get_running_loop().time() + 3.0
                while (proc.returncode is None or status.lock.locked()) and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.02)

                assert proc.returncode is not None and proc.returncode != 0
                with pytest.raises(ProcessLookupError):
                    os.kill(proc.pid, 0)
                assert actions.count("poweroff") == 1
                assert not status.lock.locked()

                # Verify no confirmed shutdown response was emitted
                rendered = b"".join(m.get("body", b"") for m in sent_messages if isinstance(m.get("body"), bytes))
                assert b"host_shutdown_requested" not in rendered
                assert b'"vm":"off"' not in rendered and b'"vm": "off"' not in rendered
        finally:
            mcp._session_manager = None

    asyncio.run(run())


# --- 5(h): Existing VM-first order and all blocking rules work unchanged ---


@pytest.mark.parametrize(
    "status_payloads,expected_reply",
    [
        # VM starting (stays starting across settled() retries) -> blocked_vm_not_ready
        (
            [b'{"host":"online","vm":"starting"}'] * 4,
            Reply(host="online", vm="starting", outcome="blocked_vm_not_ready"),
        ),
        # VM suspended -> blocked_vm_not_ready immediately
        (
            [b'{"host":"online","vm":"suspended"}'],
            Reply(host="online", vm="suspended", outcome="blocked_vm_not_ready"),
        ),
        # VM unknown -> blocked_vm_not_ready
        (
            [b'{"host":"online","vm":"unknown"}'],
            Reply(host="online", vm="unknown", outcome="blocked_vm_not_ready"),
        ),
        # Host unknown -> blocked_vm_not_ready
        (
            [b'{"host":"unknown","vm":"off"}'],
            Reply(host="unknown", vm="off", outcome="blocked_vm_not_ready"),
        ),
    ],
)
def test_shed_shutdown_blocks_when_vm_not_ready_before_any_poweroff_call(
    monkeypatch, status_payloads, expected_reply
):
    async def run():
        _, sleeps = install_virtual_clock(monkeypatch)
        actions: list[str] = []
        idx = 0

        async def fake_invoke(action):
            nonlocal idx
            actions.append(action)
            assert action == "status", "Must never invoke poweroff-check or poweroff when VM/host is not ready/off"
            out = status_payloads[min(idx, len(status_payloads) - 1)]
            idx += 1
            return 0, out

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == expected_reply
        assert "poweroff-check" not in actions
        assert "poweroff" not in actions
        if len(status_payloads) == 4:
            assert sleeps == [5, 5, 5]

    asyncio.run(run())


def test_shed_shutdown_blocked_no_rights(monkeypatch):
    async def run():
        actions: list[str] = []

        async def fake_invoke(action):
            actions.append(action)
            if action == "status":
                return 0, b'{"host":"online","vm":"ready"}'
            if action == "poweroff-check":
                return 1, b"denied"
            raise AssertionError(f"poweroff must not run without rights: {action}")

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="online", vm="ready", outcome="blocked_no_rights")
        assert actions == ["status", "poweroff-check"]

    asyncio.run(run())


def test_shed_shutdown_rc43_single_retry_succeeds(monkeypatch):
    async def run():
        _, _ = install_virtual_clock(monkeypatch)
        actions: list[str] = []
        poweroff_calls = 0

        async def fake_invoke(action):
            nonlocal poweroff_calls
            actions.append(action)
            if action == "status":
                # After first rc=43, VM finished stopping ("off") or is "ready"
                return 0, b'{"host":"online","vm":"off"}' if poweroff_calls >= 1 else b'{"host":"online","vm":"ready"}'
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                poweroff_calls += 1
                return (43, b"") if poweroff_calls == 1 else (0, b"accepted")
            raise AssertionError(action)

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="unknown", vm="off", outcome="host_shutdown_requested_after_retry")
        assert actions == ["status", "poweroff-check", "poweroff", "status", "poweroff"]

    asyncio.run(run())


def test_shed_shutdown_rc43_blocked_vm_stop_failed_when_unsettled(monkeypatch):
    async def run():
        _, _ = install_virtual_clock(monkeypatch)
        actions: list[str] = []
        status_calls = 0

        async def fake_invoke(action):
            nonlocal status_calls
            actions.append(action)
            if action == "status":
                status_calls += 1
                if status_calls == 1:
                    return 0, b'{"host":"online","vm":"ready"}'
                return 0, b'{"host":"online","vm":"suspended"}'
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                return 43, b""
            raise AssertionError(action)

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="online", vm="suspended", outcome="blocked_vm_stop_failed")
        assert actions.count("poweroff") == 1

    asyncio.run(run())


def test_shed_shutdown_rc43_twice_returns_blocked_vm_stop_failed_twice(monkeypatch):
    async def run():
        _, _ = install_virtual_clock(monkeypatch)
        actions: list[str] = []

        async def fake_invoke(action):
            actions.append(action)
            if action == "status":
                return 0, b'{"host":"online","vm":"ready"}'
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                return 43, b""
            raise AssertionError(action)

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="unknown", vm="unknown", outcome="blocked_vm_stop_failed_twice")
        assert actions.count("poweroff") == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    "rc,expected_outcome",
    [
        (42, "blocked_helper_refused"),
        (44, "blocked_other_vm_running"),
    ],
)
def test_shed_shutdown_rc42_and_rc44_blocking_rules(monkeypatch, rc, expected_outcome):
    async def run():
        actions: list[str] = []

        async def fake_invoke(action):
            actions.append(action)
            if action == "status":
                return 0, b'{"host":"online","vm":"ready"}'
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                return rc, b""
            raise AssertionError(action)

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="unknown", vm="unknown", outcome=expected_outcome)
        assert actions.count("poweroff") == 1

    asyncio.run(run())


def test_shed_shutdown_normal_first_try_accepted(monkeypatch):
    async def run():
        _, sleeps = install_virtual_clock(monkeypatch)
        actions: list[str] = []
        status_seq = [
            b'{"host":"online","vm":"starting"}',
            b'{"host":"online","vm":"ready"}',
        ]
        s_idx = 0

        async def fake_invoke(action):
            nonlocal s_idx
            actions.append(action)
            if action == "status":
                out = status_seq[min(s_idx, len(status_seq) - 1)]
                s_idx += 1
                return 0, out
            if action == "poweroff-check":
                return 0, b"poweroff-approved"
            if action == "poweroff":
                return 0, b"accepted"
            raise AssertionError(action)

        monkeypatch.setattr(status, "invoke", fake_invoke)
        res = await status.shed_shutdown()
        assert res == Reply(host="unknown", vm="off", outcome="host_shutdown_requested")
        assert actions == ["status", "status", "poweroff-check", "poweroff"]
        assert sleeps == [5]

    asyncio.run(run())

def test_power_denied_without_explicit_opt_in(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "DATA", tmp_path)
    monkeypatch.setattr(status, "power_allowed", settings.power_allowed)
    (tmp_path / "options.json").write_text(json.dumps({"allow_wake": "true", "allow_shutdown": False}))
    async def prohibited(*args):
        pytest.fail("disabled power operation made a probe")
    monkeypatch.setattr(status, "status", prohibited)
    assert asyncio.run(status.shed_start()).outcome == "wake_disabled"
    assert asyncio.run(status.shed_shutdown()).outcome == "shutdown_disabled"

@pytest.mark.parametrize("address", ["", "8.8.8.8", "127.0.0.1", "172.30.32.1", "192.168.99.33 -o ProxyCommand=oops"])
def test_non_lan_or_malformed_host_rejected(address):
    with pytest.raises(ValueError):
        settings.shed_ip({"shed_ipv4": address})

def test_user_cannot_inject_ssh_options(monkeypatch):
    monkeypatch.setattr(settings, "options", lambda: {"shed_ipv4": "192.168.99.33", "shed_ssh_user": "-F/tmp/other"})
    with pytest.raises(ValueError):
        settings.ssh_target()


@pytest.mark.parametrize("return_code, output, expected", [
    (0,b"backup_queued","backup_queued"),
    (0,b"backup_already_pending","backup_already_pending"),
    (0,b"worker_start_failed","worker_start_failed"),
    (0,b"backup_disabled","backup_disabled"),
    (0,b"accepted","uncertain_do_not_retry"),
    (43,b"","uncertain_do_not_retry"),
    (255,b"","uncertain_do_not_retry"),
])
def test_async_backup_queue_never_means_vm_is_off(monkeypatch, return_code, output, expected):
    calls=[]
    async def settled():
        return Reply(host="online",vm="ready")
    async def invoke(action):
        calls.append(action)
        if action=="poweroff-check":
            return 0,b"backup-poweroff-approved"
        return return_code,output
    monkeypatch.setattr(status,"settled",settled)
    monkeypatch.setattr(status,"invoke",invoke)
    result=asyncio.run(status.shed_shutdown())
    assert result.outcome==expected
    assert result.vm!="off"
    assert calls==["poweroff-check","poweroff"]
