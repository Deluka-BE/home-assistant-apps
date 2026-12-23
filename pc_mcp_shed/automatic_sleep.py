"""Default-off Pi 4 scheduler for Shed. MCP callers cannot invoke it."""

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re

import httpx

import settings
import status as shed
import wake_hold


PRESENCE_MAX_AGE = 300
POLL_SECONDS = 30


def enabled_entity():
    options = settings.options()
    if not isinstance(options, dict):
        return None
    entity = options.get("shed_presence_entity")
    if options.get("shed_automatic_sleep") is True and isinstance(entity, str):
        if re.fullmatch(r"person\.[a-z0-9_]{1,63}", entity):
            return entity
    return None


def current_presence(payload, entity, now):
    if not isinstance(payload, dict) or payload.get("entity_id") != entity:
        return "unknown"
    attributes = payload.get("attributes")
    if not isinstance(attributes, dict) or attributes.get("restored") is True:
        return "unknown"
    state = payload.get("state")
    if state not in ("home", "not_home"):
        return "unknown"
    try:
        reported = datetime.fromisoformat(payload["last_reported"])
        age = (now - reported).total_seconds()
    except (KeyError, TypeError, ValueError):
        return "unknown"
    return state if 0 <= age <= PRESENCE_MAX_AGE else "unknown"


async def read_presence(entity):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if token:
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            response = await client.get(
                f"http://supervisor/core/api/states/{entity}",
                headers={"Authorization": f"Bearer {token}"},
            )
        if response.status_code == 200:
            return current_presence(response.json(), entity, datetime.now(timezone.utc))
    return "unknown"


def work_is_idle(report):
    return (
        report["receiver"] == "confirmed"
        and set(report["sources"]) == set(shed.WORK_SOURCES)
        and all(value == "idle" for value in report["sources"].values())
        and not report["automatic_blockers"]
    )


async def check_once(latch: Path):
    entity = enabled_entity()
    if entity is None or not settings.power_allowed("allow_sleep"):
        return "disabled"
    state = await read_presence(entity)
    if state == "home":
        latch.unlink(missing_ok=True)
        return "home"
    if state != "not_home" or latch.exists() or shed.lock.locked():
        return "waiting"

    async with shed.lock:
        if wake_hold.active():
            return "manual_wake_hold"
        report = await shed.shed_work_status()
        if not work_is_idle(report):
            return "work_not_idle"
        capability = await shed._sleep_capability(shed.AUTOMATIC_CAPABILITIES, "automatic_sleep")
        if not capability["available"]:
            return "receiver_not_ready"
        if (await read_presence(entity) != "not_home" or enabled_entity() != entity
                or not settings.power_allowed("allow_sleep") or wake_hold.active()):
            return "presence_or_setting_changed"
        try:
            with latch.open("x"):
                pass
        except FileExistsError:
            return "waiting"
        # Keep the latch across restarts and ambiguous replies until Flip is verifiably home.
        result = await shed._submit_sleep(shed.AUTOMATIC_SLEEP)
        if result["outcome"] == "refused":
            latch.unlink()
        return result["outcome"]


async def run():
    latch = settings.DATA / "pc-mcp-automatic-sleep-attempt"
    previous = None
    while True:
        try:
            state = await check_once(latch)
        except (OSError, ValueError, TypeError, httpx.HTTPError):
            state = "unverified"
        if state != previous and state in {"sleep_requested", "uncertain_do_not_retry", "unverified"}:
            print(f"PC_MCP_AUTOMATIC_SLEEP {state}", flush=True)
        previous = state
        await asyncio.sleep(POLL_SECONDS)
