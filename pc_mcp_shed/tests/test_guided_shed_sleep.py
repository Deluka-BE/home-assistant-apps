import asyncio
import json
import re
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

import admin_ui
import status
import windows_transport


def test_work_status_preserves_active_and_unreadable_sources(monkeypatch):
    sources = dict.fromkeys(status.WORK_SOURCES, "idle")
    sources.update(gemini="unknown", codex="active")
    payload = {"sources": sources, "guided_blockers": ["gemini_unknown", "codex_active"],
               "automatic_blockers": ["gemini_unknown", "codex_active"]}
    invoke = AsyncMock(side_effect=[(0, json.dumps(payload).encode()), (0, b"unreadable")])
    monkeypatch.setattr(status, "invoke", invoke)
    assert asyncio.run(status.shed_work_status()) == {"receiver": "confirmed", **payload}
    assert asyncio.run(status.shed_work_status()) == {
        "receiver": "not_verified", "sources": dict.fromkeys(status.WORK_SOURCES, "unknown"),
    }


def test_guided_status_requires_exact_response(monkeypatch):
    async def verify():
        command = AsyncMock(side_effect=[
            (0, b'{"device_id":"shed","protocol":true,"guided_sleep":true}'),
            (0, b'{"device_id":"shed","protocol":1,"guided_sleep":true}'),
            (0, idle_report()),
            (65, b""),
        ])
        monkeypatch.setattr(status, "invoke", command)
        monkeypatch.setattr(status, "power_allowed", lambda option: option == "allow_sleep")
        assert not (await status.shed_guided_sleep_status())["available"]
        assert await status.request_guided_sleep() == {"outcome": "refused"}
        assert [c.args for c in command.await_args_list] == [
            (status.GUIDED_CAPABILITIES,), (status.GUIDED_CAPABILITIES,), (status.WORK_STATUS,), (status.GUIDED_SLEEP,),
        ]
    asyncio.run(verify())


@pytest.mark.parametrize(("changes", "reason"), [
    ({}, "ready"),
    ({"t3": "active"}, "blocked_active_work"),
    ({"t3": "unknown"}, "not_available"),
    ({"codex": "active"}, "blocked_active_work"),
    ({"backups": "unknown"}, "not_available"),
    ({"gemini": "retired"}, "not_available"),
    ({"t3": None}, "not_available"),
])
def test_shed_mcp_check_requires_live_work_even_with_retired_mao(monkeypatch, changes, reason):
    async def verify():
        sources = dict.fromkeys(status.WORK_SOURCES, "idle")
        sources.update(mao="retired", t3="idle")
        for name, state in changes.items():
            if state is None:
                del sources[name]
            else:
                sources[name] = state
        reply = {"sources": sources, "guided_blockers": [], "automatic_blockers": []}
        command = AsyncMock(side_effect=[
            (0, b'{"device_id":"shed","protocol":1,"manual_sleep":true}'),
            (0, json.dumps(reply).encode()),
        ])
        monkeypatch.setattr(status, "invoke", command)
        monkeypatch.setattr(status, "power_allowed", lambda option: option == "allow_sleep")
        async with create_connected_server_and_client_session(windows_transport.app) as session:
            result = await session.call_tool("pc_device_power", {
                "device_id": "shed", "action": "sleep", "check_only": True,
            })
        assert result.structuredContent["reason"] == reason
        assert [c.args for c in command.await_args_list] == [(status.MANUAL_CAPABILITIES,), (status.WORK_STATUS,)]
    asyncio.run(verify())


@pytest.mark.parametrize(("source", "state", "outcome"), [
    ("codex", "active", "blocked_active_work"),
    ("backups", "active", "blocked_active_work"),
    ("gemini", "unknown", "not_available"),
    ("antigravity", "stale", "not_available"),
])
def test_shed_mcp_refuses_blocked_sleep_without_sending_a_sleep_command(monkeypatch, source, state, outcome):
    async def verify():
        sources = dict.fromkeys(status.WORK_SOURCES, "idle")
        sources[source] = state
        blockers = [f"{source}_{state}"]
        report = {"sources": sources, "guided_blockers": blockers, "automatic_blockers": blockers}
        capability = {"device_id": "shed", "protocol": 1, "manual_sleep": True}
        command = AsyncMock(side_effect=[
            (0, json.dumps(capability).encode()),
            (0, json.dumps(report).encode()),
            (0, json.dumps(capability).encode()),
            (0, json.dumps(report).encode()),
        ])
        monkeypatch.setattr(status, "invoke", command)
        monkeypatch.setattr(status, "power_allowed", lambda option: option == "allow_sleep")
        async with create_connected_server_and_client_session(windows_transport.app) as session:
            for check in (True, False):
                result = await session.call_tool("pc_device_power", {"device_id": "shed", "action": "sleep", "check_only": check})
                assert result.structuredContent["outcome"] == "refused"
                assert result.structuredContent["reason"] == outcome
                assert result.structuredContent["blockers"] == blockers
        assert [c.args for c in command.await_args_list] == [
            (status.MANUAL_CAPABILITIES,), (status.WORK_STATUS,),
            (status.MANUAL_CAPABILITIES,), (status.WORK_STATUS,),
        ]
    asyncio.run(verify())


def test_shed_mcp_sends_one_sleep_command_under_persistent_authorization(monkeypatch):
    async def verify():
        allowed = b'{"device_id":"shed","protocol":1,"manual_sleep":true}'
        command = AsyncMock(side_effect=[(0, allowed), (0, idle_report()), (0, allowed), (0, idle_report()), (255, b"")])
        monkeypatch.setattr(status, "invoke", command)
        monkeypatch.setattr(status, "power_allowed", lambda option: option == "allow_sleep")
        async with create_connected_server_and_client_session(windows_transport.app) as session:
            cap = await session.call_tool("pc_device_power", {"device_id": "shed", "action": "sleep", "check_only": True})
            assert cap.structuredContent["outcome"] == "ready"
            result = await session.call_tool("pc_device_power", {"device_id": "shed", "action": "sleep"})
            assert result.structuredContent["outcome"] == "requested"
            assert result.structuredContent["reason"] == "uncertain_do_not_retry"
        assert [c.args for c in command.await_args_list] == [
            (status.MANUAL_CAPABILITIES,), (status.WORK_STATUS,),
            (status.MANUAL_CAPABILITIES,), (status.WORK_STATUS,), (status.MANUAL_SLEEP,),
        ]
    asyncio.run(verify())


def idle_report():
    return json.dumps({
        "sources": dict.fromkeys(status.WORK_SOURCES, "idle"),
        "guided_blockers": [],
        "automatic_blockers": [],
    }).encode()


def test_shed_shutdown_check_and_request_both_deny_active_backup(monkeypatch):
    async def verify():
        sources = dict.fromkeys(status.WORK_SOURCES, "idle")
        sources["backups"] = "active"
        invoke = AsyncMock(return_value=(0, b"poweroff-approved"))
        monkeypatch.setattr(status, "invoke", invoke)
        monkeypatch.setattr(status, "power_allowed", lambda _: True)
        monkeypatch.setattr(status, "settled", AsyncMock(return_value=status.Reply(host="online", vm="ready")))
        monkeypatch.setattr(status, "shed_work_status", AsyncMock(return_value={"receiver": "confirmed", "sources": sources}))
        async with create_connected_server_and_client_session(windows_transport.app) as session:
            for check in (True, False):
                result = await session.call_tool("pc_device_power", {
                    "device_id": "shed", "action": "shutdown", "check_only": check,
                })
                assert result.structuredContent["outcome"] == "refused"
                assert result.structuredContent["blockers"] == ["backups_active"]
        assert [c.args for c in invoke.await_args_list] == [("poweroff-check",), ("poweroff-check",)]
    asyncio.run(verify())


def test_shed_start_check_sends_no_packet_and_live_dispatch_records_hold_first(monkeypatch):
    async def verify():
        notes = []
        monkeypatch.setattr(status, "power_allowed", lambda _: True)
        monkeypatch.setattr(status, "status", AsyncMock(return_value=status.Reply(outcome="unknown")))
        monkeypatch.setattr(status, "wol_mac", lambda: b"mac")
        monkeypatch.setattr(status, "wol_route", lambda: ("address", "broadcast"))
        monkeypatch.setattr(status.wake_hold, "_duration", lambda: 1800)
        monkeypatch.setattr(status.wake_hold, "remember", lambda: notes.append("hold"))
        monkeypatch.setattr(status, "send_wake", lambda: notes.append("packet"))
        monkeypatch.setattr(status, "verify_ready", AsyncMock(
            return_value=status.Reply(host="online", vm="ready", outcome="wake_verified_ready"),
        ))
        async with create_connected_server_and_client_session(windows_transport.app) as session:
            args = {"device_id": "shed", "action": "start"}
            result = await session.call_tool("pc_device_power", {**args, "check_only": True})
            assert result.structuredContent["outcome"] == "ready" and not notes
            result = await session.call_tool("pc_device_power", args)
            assert result.structuredContent["outcome"] == "executed"
            assert result.structuredContent["reason"] == "wake_verified_ready"
            assert notes == ["hold", "packet"]
    asyncio.run(verify())


@pytest.mark.parametrize("available", [False, True])
def test_ingress_guided_sleep_only_submits_explicit_confirmation(available):
    async def verify():
        submitted = AsyncMock(return_value={"outcome": "fixture"})
        app = admin_ui.build_app(
            object(), "", guided_sleep_status=AsyncMock(return_value={"available": available}),
            request_guided_sleep=submitted,
        )
        proxy = httpx.ASGITransport(app=app, client=(admin_ui.SUPERVISOR_IP, 50000))
        async with httpx.AsyncClient(
            transport=proxy, base_url="http://ha.test", headers={"x-remote-user-id": "admin-fixture"},
        ) as client:
            response = await client.get("/shed-guided-sleep")
            assert response.status_code == 200
            assert ("Shed in slaapstand zetten" in response.text) is available
            assert (await client.post("/shed-guided-sleep", data={"confirm": "yes", "csrf": "forged"})).status_code == 403
            submitted.assert_not_awaited()
            if available:
                token = re.search(r'name="csrf" value="([a-f0-9]+)"', response.text)[1]
                assert (await client.post("/shed-guided-sleep", data={"csrf": token})).status_code == 400
                submitted.assert_not_awaited()
                assert (await client.post("/shed-guided-sleep", data={"confirm": "yes", "csrf": token})).status_code == 200
                submitted.assert_awaited_once()
    asyncio.run(verify())
