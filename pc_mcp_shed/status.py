import asyncio
import json
import socket
from typing import Literal
from anyio import CancelScope
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel
from device_actions import VM_COMMANDS
from settings import power_allowed, ssh_target, wol_mac, wol_route
import wake_hold

class Reply(BaseModel):
    host: Literal["online", "unknown"] = "unknown"
    vm: Literal["ready", "starting", "off", "suspended", "unknown"] = "unknown"
    outcome: str = "checked"
    blockers: list[str] | None = None

app = FastMCP("PC MCP")
lock = asyncio.Lock()
legacy_ready = True
GUIDED_CAPABILITIES = "shed-guided-sleep-capabilities"
GUIDED_SLEEP = "shed-guided-sleep"
WORK_STATUS = "shed-work-status"
MANUAL_CAPABILITIES = "shed-manual-capabilities"
MANUAL_SLEEP = "shed-manual-sleep"
AUTOMATIC_CAPABILITIES = "shed-automatic-capabilities"
AUTOMATIC_SLEEP = "shed-automatic-sleep"
SLEEP_COMMANDS = (GUIDED_CAPABILITIES, GUIDED_SLEEP, MANUAL_CAPABILITIES, MANUAL_SLEEP,
                  AUTOMATIC_CAPABILITIES, AUTOMATIC_SLEEP)
WORK_SOURCES = ("mao", "codex", "gemini", "antigravity", "backups")

async def invoke(action, *, expected_target=None):
    managed_command = action in VM_COMMANDS.values() or action in (*SLEEP_COMMANDS, WORK_STATUS)
    if not legacy_ready or (not managed_command and action not in ("status", "poweroff-check", "poweroff")):
        return 255, b""
    try:
        target = ssh_target()
    except (ValueError, OSError):
        return 255, b""
    if expected_target is not None and target != expected_target:
        return 255, b""
    p = await asyncio.create_subprocess_exec(
        "/usr/bin/ssh", "-F", "/dev/null", "-T",
        "-oBatchMode=yes", "-oConnectTimeout=3", "-oIdentitiesOnly=yes",
        "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
        "-oUserKnownHostsFile=/data/known_hosts", "-oClearAllForwardings=yes",
        "-oIdentityAgent=none", "-i", "/data/status_ed25519",
        target, action, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if managed_command:
            out = await asyncio.wait_for(_managed_output(p), 9)
        else:
            out, _ = await asyncio.wait_for(p.communicate(), 330 if action == "poweroff" else 24)
        return p.returncode, out.strip()
    except (ValueError, TimeoutError, asyncio.CancelledError) as e:
        if p.returncode is None:
            try: p.kill()
            except ProcessLookupError: pass
        # An AnyIO request scope can cancel each await during cleanup.
        with CancelScope(shield=True):
            await p.wait()
        if isinstance(e, asyncio.CancelledError): raise
        return 255, b""


async def _managed_output(process):
    try:
        await process.stdout.readexactly(1025)
    except asyncio.IncompleteReadError as err:
        await process.wait()
        return err.partial
    raise ValueError("Managed receiver reply too large")

async def shed_work_status() -> dict:
    """Lees de werkbronnen en slaapblokkades op Shed."""
    try:
        rc, raw = await invoke(WORK_STATUS)
        value = json.loads(raw) if rc == 0 else None
        if isinstance(value, dict) and set(value) == {"sources", "guided_blockers", "automatic_blockers"}:
            sources = value["sources"]
            if (
                isinstance(sources, dict)
                and set(sources) in (set(WORK_SOURCES), {*WORK_SOURCES, "t3"})
                and all(
                    state in ("idle", "active", "unknown", "stale")
                    or (source == "mao" and state == "retired" and "t3" in sources)
                    for source, state in sources.items()
                )
                and all(isinstance(value[key], list) and all(isinstance(item, str) for item in value[key])
                        for key in ("guided_blockers", "automatic_blockers"))
            ):
                return {"receiver": "confirmed", **value}
    except (OSError, ValueError):
        pass
    return {"receiver": "not_verified", "sources": dict.fromkeys(WORK_SOURCES, "unknown")}


async def shed_guided_sleep_status() -> dict:
    return await _sleep_capability(GUIDED_CAPABILITIES, "guided_sleep")


async def _sleep_capability(command, field):
    try:
        rc, raw = await invoke(command)
        value = json.loads(raw) if rc == 0 else None
        if (
            isinstance(value, dict) and set(value) == {"device_id", "protocol", field}
            and value["device_id"] == "shed" and type(value["protocol"]) is int
            and value["protocol"] == 1 and type(value[field]) is bool
        ):
            return {"available": value[field], "receiver": "confirmed"}
    except (OSError, ValueError):
        pass
    return {"available": False, "receiver": "not_verified"}


async def _manual_route():
    capability = await _sleep_capability(MANUAL_CAPABILITIES, "manual_sleep")
    if capability["receiver"] == "confirmed":
        return capability, MANUAL_SLEEP
    return await shed_guided_sleep_status(), GUIDED_SLEEP


async def shed_manual_sleep_status():
    check = await request_manual_sleep(check_only=True)
    return {"available": check["outcome"] == "ready"}


async def _submit_sleep(command):
    try:
        rc, raw = await invoke(command)
        if rc == 65:
            return {"outcome": "refused"}
        if rc == 0 and json.loads(raw) == {"device_id": "shed", "outcome": "sleep_requested"}:
            return {"outcome": "sleep_requested"}
    except (OSError, ValueError):
        pass
    return {"outcome": "uncertain_do_not_retry"}


def _observed_work_blockers(report):
    if report["receiver"] != "confirmed":
        return ["work_status_unverified"]
    sources = report["sources"]
    return [
        f"{source}_{state}" for source, state in sources.items()
        if state != "idle" and not (source == "mao" and state == "retired" and "t3" in sources)
    ]


async def work_blockers():
    return _observed_work_blockers(await shed_work_status())


async def _request_manual_sleep(route, *, check_only=False):
    async with lock:
        if not power_allowed("allow_sleep"):
            return {"outcome": "sleep_disabled"}
        capability, command = await route()
        report = await shed_work_status()
        if not power_allowed("allow_sleep"):
            return {"outcome": "sleep_disabled"}
        blockers = _observed_work_blockers(report)
        if any(reason.endswith("_active") for reason in blockers):
            return {"outcome": "blocked_active_work", "blockers": blockers}
        if capability["receiver"] != "confirmed":
            return {"outcome": "sleep_receiver_unverified", "blockers": blockers}
        if capability["available"] and not blockers:
            return {"outcome": "ready"} if check_only else await _submit_sleep(command)
        if not blockers:
            name = "guided_blockers" if command == GUIDED_SLEEP else "automatic_blockers"
            blockers = report.get(name) or ["manual_sleep_not_authorized"]
        return {"outcome": "not_available", "blockers": blockers}


async def _guided_route():
    return await shed_guided_sleep_status(), GUIDED_SLEEP


async def request_guided_sleep() -> dict:
    return await _request_manual_sleep(_guided_route)


async def request_manual_sleep(*, check_only=False) -> dict:
    return await _request_manual_sleep(_manual_route, check_only=check_only)


async def status():
    rc, out = await invoke("status")
    if rc == 0:
        try:
            reply = Reply.model_validate_json(out)
            if reply.host == "online" or reply.vm != "ready":
                return reply
        except ValueError:
            pass
    return Reply(outcome="unknown")

async def shed_status() -> Reply:
    """Lees de status van de host en de VM. Wijzigt niets."""
    return await status()

WAKE_VERIFY_SECONDS = 45.0
WAKE_POLL_SECONDS = 2.0
WAKE_PROBE_SECONDS = 6.0


def send_wake():
    source_ip, broadcast_ip = wol_route()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((source_ip, 0))
        sock.sendto(b"\xff" * 6 + wol_mac() * 16, (broadcast_ip, 9))


async def verify_ready(initial, wake_sent):
    clock = asyncio.get_running_loop()
    deadline = clock.time() + WAKE_VERIFY_SECONDS
    current = initial
    last_online = initial if initial.host == "online" else None
    while True:
        if current.host == "online" and current.vm == "ready":
            return Reply(
                host="online",
                vm="ready",
                outcome="wake_verified_ready" if wake_sent else "already_ready",
            )
        remaining = deadline - clock.time()
        if remaining <= 0:
            break
        try:
            observed = await asyncio.wait_for(status(), min(remaining, WAKE_PROBE_SECONDS))
            current = observed
            if observed.host == "online":
                last_online = observed
        except TimeoutError:
            current = Reply(outcome="unknown")
        if current.host == "online" and current.vm == "ready":
            continue
        remaining = deadline - clock.time()
        if remaining > 0:
            await asyncio.sleep(min(remaining, WAKE_POLL_SECONDS))
    if current.host == "online":
        return Reply(host="online", vm=current.vm, outcome="host_online_vm_not_ready")
    if last_online is not None:
        return Reply(host="unknown", vm="unknown", outcome="host_last_online_now_unconfirmed")
    return Reply(outcome="wake_sent_no_status_after_45s" if wake_sent else "status_not_verified")


async def shed_start(*, check_only=False) -> Reply:
    """Wek de Shed alleen op verzoek. Bevestig gereed pas als de Shed en de VM antwoorden."""
    if not legacy_ready or not power_allowed("allow_wake"):
        return Reply(outcome="wake_disabled")
    async with lock:
        try:
            s = await asyncio.wait_for(status(), 4.0)
        except TimeoutError:
            s = Reply(outcome="unknown")
        wake_sent = s.host != "online"
        if wake_sent:
            if not power_allowed("allow_wake"):
                return Reply(outcome="wake_disabled")
            try:
                wol_mac()
                wol_route()
                wake_hold._duration()
            except (OSError, ValueError):
                return Reply(outcome="wake_route_unavailable")
            if check_only:
                return Reply(outcome="ready")
            try:
                wake_hold.remember()
                send_wake()
            except (OSError, ValueError):
                return Reply(outcome="wake_route_unavailable")
        if check_only:
            return Reply(host=s.host, vm=s.vm, outcome="ready")
        return await verify_ready(s, wake_sent)


async def settled():
    s = await status()
    for _ in range(3):
        if s.vm != "starting":
            break
        await asyncio.sleep(5)
        s = await status()
    return s

async def shed_shutdown(*, check_only=False) -> Reply:
    """Op expliciet verzoek: eerst VM netjes uit, pas daarna de Shed."""
    if not legacy_ready or not power_allowed("allow_shutdown"):
        return Reply(outcome="shutdown_disabled")
    async with lock:
        s = await settled()
        if s.host != "online" or s.vm not in ("ready", "off"):
            s.outcome = "blocked_vm_not_ready"
            return s
        approval = await invoke("poweroff-check")
        if approval not in ((0, b"poweroff-approved"), (0, b"backup-poweroff-approved")):
            s.outcome = "blocked_no_rights"
            return s
        if not power_allowed("allow_shutdown"):
            return Reply(outcome="shutdown_disabled")
        blockers = await work_blockers()
        if blockers:
            return Reply(host=s.host, vm=s.vm, outcome="work_blocks_shutdown", blockers=blockers)
        if check_only:
            return Reply(host=s.host, vm=s.vm, outcome="ready")
        rc, out = await invoke("poweroff")
        if approval == (0, b"backup-poweroff-approved"):
            # A queued or refused backup is not a shutdown and never triggers a retry.
            async_outcomes = {b"backup_queued", b"backup_already_pending",
                              b"backup_disabled", b"worker_start_failed"}
            if rc == 0 and out in async_outcomes:
                s.outcome = out.decode("ascii")
                return s
            return Reply(outcome="uncertain_do_not_retry")
        retried = False
        if rc == 43:
            s = await settled()
            if s.host != "online" or s.vm not in ("ready", "off"):
                s.outcome = "blocked_vm_stop_failed"
                return s
            if not power_allowed("allow_shutdown"):
                return Reply(outcome="shutdown_disabled")
            blockers = await work_blockers()
            if blockers:
                return Reply(host=s.host, vm=s.vm, outcome="work_blocks_shutdown", blockers=blockers)
            retried = True
            rc, out = await invoke("poweroff")
        if rc == 0 and out == b"accepted":
            return Reply(vm="off", outcome="host_shutdown_requested_after_retry" if retried else "host_shutdown_requested")
        return Reply(outcome={42:"blocked_helper_refused", 43:"blocked_vm_stop_failed_twice",
                              44:"blocked_other_vm_running"}.get(rc,"uncertain_do_not_retry"))

if __name__ == "__main__":
    app.run(transport="stdio")
