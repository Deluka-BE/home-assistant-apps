import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

import automatic_sleep as auto
import wake_hold


ENTITY = "person.flip"
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


@pytest.mark.parametrize(("state", "age", "expected"), [
    ("home", 30, "home"), ("not_home", 30, "not_home"),
    ("not_home", 301, "unknown"), ("not_home", -1, "unknown"),
    ("unavailable", 30, "unknown"), ("unknown", 30, "unknown"),
])
def test_presence_requires_fresh_known_report(state, age, expected):
    payload = {"entity_id": ENTITY, "state": state, "attributes": {},
               "last_reported": (NOW - timedelta(seconds=age)).isoformat()}
    assert auto.current_presence(payload, ENTITY, NOW) == expected
    assert auto.current_presence({**payload, "attributes": {"restored": True}}, ENTITY, NOW) == "unknown"
    assert auto.current_presence({**payload, "entity_id": "person.other"}, ENTITY, NOW) == "unknown"


@pytest.fixture
def controls(monkeypatch, tmp_path):
    state = {"enabled": True, "allowed": True, "presence": "not_home"}
    report = {"receiver": "confirmed", "sources": dict.fromkeys(auto.shed.WORK_SOURCES, "idle"),
              "automatic_blockers": []}
    monkeypatch.setattr(auto, "enabled_entity", lambda: ENTITY if state["enabled"] else None)
    monkeypatch.setattr(auto.settings, "power_allowed", lambda option: option == "allow_sleep" and state["allowed"])
    monkeypatch.setattr(auto, "read_presence", AsyncMock(side_effect=lambda _: state["presence"]))
    monkeypatch.setattr(auto.shed, "lock", asyncio.Lock())
    monkeypatch.setattr(auto.shed, "shed_work_status", AsyncMock(return_value=report))
    monkeypatch.setattr(auto.shed, "_sleep_capability", AsyncMock(return_value={"available": True}))
    submit = AsyncMock(return_value={"outcome": "sleep_requested"})
    monkeypatch.setattr(auto.shed, "_submit_sleep", submit)
    return state, report, submit, tmp_path / "attempt"


@pytest.mark.parametrize(("source", "status"), [
    ("mao", "active"), ("codex", "active"), ("gemini", "unknown"),
    ("antigravity", "stale"), ("backups", "active"),
])
def test_automatic_sleep_refuses_any_busy_or_unverified_work(controls, source, status):
    _, report, submit, latch = controls
    report["sources"][source] = status
    assert asyncio.run(auto.check_once(latch)) == "work_not_idle"
    submit.assert_not_called()
    assert not latch.exists()


def test_automatic_sleep_disabled_home_unknown_and_receiver_refusal(controls):
    state, _, submit, latch = controls
    state["enabled"] = False
    assert asyncio.run(auto.check_once(latch)) == "disabled"
    auto.read_presence.assert_not_called()
    state.update(enabled=True, allowed=False)
    assert asyncio.run(auto.check_once(latch)) == "disabled"
    auto.read_presence.assert_not_called()
    state.update(allowed=True, presence="unknown")
    assert asyncio.run(auto.check_once(latch)) == "waiting"
    state["presence"] = "home"
    assert asyncio.run(auto.check_once(latch)) == "home"
    state["presence"] = "not_home"
    auto.shed._sleep_capability.return_value = {"available": False}
    assert asyncio.run(auto.check_once(latch)) == "receiver_not_ready"
    submit.assert_not_called()


def test_automatic_sleep_rechecks_presence_and_configuration(controls):
    state, _, submit, latch = controls
    auto.read_presence.side_effect = ["not_home", "home"]
    assert asyncio.run(auto.check_once(latch)) == "presence_or_setting_changed"
    def disable(entity):
        state["enabled"] = False
        return "not_home"
    auto.read_presence.side_effect = disable
    assert asyncio.run(auto.check_once(latch)) == "presence_or_setting_changed"
    submit.assert_not_called()
    assert not latch.exists()


def test_automatic_sleep_one_attempt_until_verified_home(controls):
    state, _, submit, latch = controls
    submit.return_value = {"outcome": "uncertain_do_not_retry"}
    assert asyncio.run(auto.check_once(latch)) == "uncertain_do_not_retry"
    assert asyncio.run(auto.check_once(latch)) == "waiting"
    submit.assert_awaited_once_with(auto.shed.AUTOMATIC_SLEEP)
    state["presence"] = "home"
    assert asyncio.run(auto.check_once(latch)) == "home"
    assert not latch.exists()
    state["presence"] = "not_home"
    submit.return_value = {"outcome": "sleep_requested"}
    assert asyncio.run(auto.check_once(latch)) == "sleep_requested"
    assert asyncio.run(auto.check_once(latch)) == "waiting"
    assert submit.await_count == 2


def test_manual_wake_hold_survives_restart_and_forces_fresh_checks(controls, monkeypatch, tmp_path):
    state, report, submit, latch = controls
    clock = [1000.0]
    monkeypatch.setattr(wake_hold.settings, "DATA", tmp_path)
    monkeypatch.setattr(wake_hold, "_duration", lambda: 60)
    monkeypatch.setattr(wake_hold.time, "time", lambda: clock[0])
    wake_hold.remember()
    assert asyncio.run(auto.check_once(latch)) == "manual_wake_hold"
    auto.shed.shed_work_status.assert_not_called()
    submit.assert_not_called()
    clock[0] += 60
    report["sources"]["backups"] = "active"
    assert asyncio.run(auto.check_once(latch)) == "work_not_idle"
    report["sources"]["backups"] = "idle"
    state["presence"] = "home"
    assert asyncio.run(auto.check_once(latch)) == "home"
    submit.assert_not_called()
    state["presence"] = "not_home"
    assert asyncio.run(auto.check_once(latch)) == "sleep_requested"
    submit.assert_awaited_once_with(auto.shed.AUTOMATIC_SLEEP)


def test_bad_wake_snapshot_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_hold.settings, "DATA", tmp_path)
    (tmp_path / "pc-mcp-shed-manual-wake").write_text("NaN")
    with pytest.raises(ValueError):
        wake_hold.active()
