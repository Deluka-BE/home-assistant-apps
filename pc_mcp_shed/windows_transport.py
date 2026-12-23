"""Pinned SSH transport and policy for the registered devices."""
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
from time import monotonic
import re
import subprocess
import tempfile
from typing import Literal, get_args

from anyio import CancelScope
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from device_actions import HOST_ACTIONS, VM_ACTIONS, VM_COMMANDS, DevicePowerAction, PowerAction, action_family
from devices import Registry, connection, connection_identity
from settings import DATA, host_pin, power_allowed, ssh_target
import status as shed
from status import app, shed_status

REGISTRY = Registry(DATA / "pc-mcp" / "devices.json")
IDENTITY = DATA / "pc-mcp" / "windows_ed25519"
MAX_REPLY = 1024
LOCK = asyncio.Lock()
CAPABILITIES_TTL = 60
_capabilities = {}
Detail = Literal["ssh_key_unavailable", "ssh_transport_error", "ssh_timeout",
                 "ssh_failed", "receiver_disabled", "receiver_invalid_action",
                 "receiver_uncertain", "receiver_identity_mismatch", "response_invalid", "response_too_large",
                 "receiver_check_unsupported"]
WindowsStage = Literal["shutdown_win32", "launch_win32", "exit_code", "timeout", "system_path", "launch_failed"]
WINDOWS_ERROR = re.compile(
    rb"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY "
    rb"(shutdown_win32|launch_win32|exit_code|timeout|system_path|launch_failed) (-?[0-9]{1,10})"
)


class WindowsDiagnostic(BaseModel):
    stage: WindowsStage
    code: int


class DeviceReply(BaseModel):
    device_id: str
    host: Literal["online", "unknown"] = "unknown"
    outcome: str
    vm: Literal["ready", "starting", "off", "suspended", "unknown"] | None = None
    detail: Detail | None = None
    windows_diagnostic: WindowsDiagnostic | None = None
    blockers: list[str] | None = None


class PowerResult(BaseModel):
    device_id: str
    action: str
    check_only: bool
    outcome: Literal["ready", "executed", "requested", "refused", "not_supported"]
    reason: str
    host: Literal["online", "unknown"] = "unknown"
    vm: Literal["ready", "starting", "off", "suspended", "unknown"] | None = None
    detail: Detail | None = None
    windows_diagnostic: WindowsDiagnostic | None = None
    blockers: list[str] | None = None


@dataclass(frozen=True)
class WireReply:
    host: str
    outcome: str


@dataclass(frozen=True)
class WireCapabilities:
    actions: frozenset[str]


@dataclass(frozen=True)
class WireFailure:
    detail: Detail
    windows_diagnostic: WindowsDiagnostic | None = None


class ReplyTooLarge(ValueError):
    pass


def prepare_windows_identity():
    """Only print/show the public half; avoid replacing an existing private key."""
    REGISTRY._ensure_dir()
    if not IDENTITY.exists():
        with tempfile.TemporaryDirectory(prefix=".identity-", dir=IDENTITY.parent) as temp:
            path = Path(temp) / "key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pc-mcp-windows", "-f", str(path)],
                           check=True, timeout=8)
            try:
                os.link(path, IDENTITY)
            except FileExistsError:
                pass
    if IDENTITY.is_symlink() or IDENTITY.stat().st_mode & 0o077:
        raise ValueError("Unsafe Windows client identity permissions")
    result = subprocess.check_output(["ssh-keygen", "-y", "-f", str(IDENTITY)],
                                     text=True, stdin=subprocess.DEVNULL, timeout=5).split()
    if len(result) < 2:
        raise ValueError("Missing Windows public identity")
    return " ".join(result[:2])


async def _close_process(proc):
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    with CancelScope(shield=True):
        await proc.wait()


async def _read_limited(stream):
    data = bytearray()
    while len(data) <= MAX_REPLY:
        chunk = await stream.read(min(256, MAX_REPLY + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise ReplyTooLarge


async def _exchange(proc):
    tasks = [asyncio.create_task(_read_limited(proc.stdout)),
             asyncio.create_task(_read_limited(proc.stderr))]
    try:
        out, err = await asyncio.gather(*tasks)
        return await proc.wait(), out, err
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)



def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate reply field")
    return result


def _managed_reply(action, raw, device_id, family):
    try:
        body = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(body, dict) or body.get("device_id") != device_id:
            return WireFailure("response_invalid")
        if action == "capabilities":
            actions = body.get("actions")
            if (
                set(body) != {"device_id", "protocol", "actions"}
                or type(body["protocol"]) is not int or body["protocol"] != 1
                or not isinstance(actions, list)
                or len(actions) > len(family)
                or any(not isinstance(value, str) or value not in family for value in actions)
                or len(set(actions)) != len(actions)
            ):
                return WireFailure("response_invalid")
            return WireCapabilities(frozenset(actions))
        expected = {"device_id": device_id, "host": "unknown", "outcome": f"{action}_requested"}
        if action in family and body == expected:
            return WireReply("unknown", expected["outcome"])
    except (ValueError, RecursionError):
        pass
    return WireFailure("response_invalid")

def _classify(action, rc, raw, err, device_id="desktop"):
    # Only fixed receiver markers matched exactly; never return remote text.
    if rc != 0:
        if action == "poweroff-check" and not raw.strip():
            if rc == 64 and err.strip() in (b"", b"PC_MCP_UNSUPPORTED_COMMAND"):
                return WireFailure("receiver_check_unsupported")
            if rc == 65 and err.strip() in (b"", b"PC_MCP_POWEROFF_DISABLED"):
                return WireFailure("receiver_disabled")
        if action in HOST_ACTIONS and rc == 65 and not raw.strip() and not err.strip():
            return WireFailure("receiver_disabled")
        if action == "poweroff" and rc == 1 and not raw.strip():
            match = WINDOWS_ERROR.fullmatch(err.strip())
            if match:
                code = int(match[2])
                if -(2**31) <= code < 2**31:
                    return WireFailure("receiver_uncertain",
                                       WindowsDiagnostic(stage=match[1].decode("ascii"), code=code))
        known = {
            (65, b"PC_MCP_POWEROFF_DISABLED"): "receiver_disabled",
            (64, b"PC_MCP_UNSUPPORTED_COMMAND"): "receiver_invalid_action",
            (66, b"PC_MCP_WRONG_DEVICE"): "receiver_identity_mismatch",
            (1, b"PC_MCP_POWER_RESULT_UNCERTAIN_DO_NOT_RETRY"): "receiver_uncertain",
        }
        code = known.get((rc, err.strip()), "ssh_failed") if not raw.strip() else "ssh_failed"
        return WireFailure(code)
    if action in HOST_ACTIONS or action == "capabilities":
        return WireFailure("response_invalid") if err.strip() else _managed_reply(action, raw, device_id, HOST_ACTIONS)
    expected = {
        "status": {"host": "online", "outcome": "checked"},
        "poweroff-check": {"host": "online", "outcome": "shutdown_allowed"},
        "poweroff": {"host": "unknown", "outcome": "shutdown_requested"},
    }[action]
    try:
        if json.loads(raw) != {"device_id": device_id, **expected} or err.strip():
            return WireFailure("response_invalid")
    except (ValueError, RecursionError):
        return WireFailure("response_invalid")
    return WireReply(**expected)


async def invoke_windows(device, action):
    if device["kind"] not in ("windows", "linux") or connection(device) != "openssh":
        raise ValueError("Unknown SSH device")
    if action == "poweroff" and (device["kind"] != "windows" or device["id"] != "desktop"):
        raise ValueError("Unsupported legacy shutdown target")
    if action not in ("status", "poweroff", "capabilities", "poweroff-check") and action not in HOST_ACTIONS:
        raise ValueError("Unknown device action")
    try:
        if not IDENTITY.is_file() or IDENTITY.is_symlink():
            return WireFailure("ssh_key_unavailable")
        with tempfile.TemporaryDirectory(prefix=".pin-", dir=IDENTITY.parent) as temp:
            known = Path(temp) / "known_hosts"
            known.write_text(host_pin(device["host_key"], device["ipv4"]), encoding="ascii")
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "/usr/bin/ssh", "-F", "/dev/null", "-T",
                    "-oBatchMode=yes", "-oConnectTimeout=3", "-oIdentitiesOnly=yes",
                    "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
                    "-oClearAllForwardings=yes", "-oIdentityAgent=none",
                    "-oControlMaster=no", "-oControlPath=none", "-oConnectionAttempts=1",
                    "-oPreferredAuthentications=publickey",
                    f"-oUserKnownHostsFile={known}", "-i", str(IDENTITY),
                    f"{device['user']}@{device['ipv4']}", action,
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                rc, raw, err = await asyncio.wait_for(_exchange(proc), 7 if action in ("status", "capabilities", "poweroff-check") else 15)
                return _classify(action, rc, raw, err, device["id"])
            finally:
                if proc is not None and proc.returncode is None:
                    await _close_process(proc)
    except ReplyTooLarge:
        return WireFailure("response_too_large")
    except TimeoutError:
        return WireFailure("ssh_timeout")
    except (OSError, ValueError):
        return WireFailure("ssh_transport_error")


def _windows_device(device_id):
    try:
        return REGISTRY.windows(device_id), None
    except (OSError, ValueError):
        return None, "registry_unavailable"


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
async def pc_devices() -> list[dict]:
    """Toon de toestel-ID's, namen en beschikbare opties. Start of stopt niets."""
    try:
        devices = [{k: d[k] for k in ("id", "label", "kind", "allow_shutdown")}
                   for d in REGISTRY.devices()]
        devices[0]["allow_shutdown"] = power_allowed("allow_shutdown")
        return devices
    except (OSError, ValueError):
        return []


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
async def pc_device_status(device_id: str) -> DeviceReply:
    """Lees de status met een exacte toestel-ID; wijzigt niets."""
    if device_id == "shed":
        reply = await shed_status()
        return DeviceReply(device_id=device_id, host=reply.host, outcome=reply.outcome, vm=reply.vm)
    try:
        device = REGISTRY.device(device_id)
    except (OSError, ValueError):
        return DeviceReply(device_id=device_id, outcome="registry_unavailable")
    if device is None or connection(device) == "none":
        return DeviceReply(device_id=device_id, outcome="unknown_device")
    if device["kind"] == "vm":
        reply = await shed_status()
        return DeviceReply(device_id=device_id, host=reply.host, outcome=reply.outcome, vm=reply.vm)
    reply = await invoke_windows(device, "status")
    if not isinstance(reply, WireReply):
        detail = reply.detail if isinstance(reply, WireFailure) else None
        return DeviceReply(device_id=device_id, outcome="not_verified", detail=detail)
    return DeviceReply(device_id=device_id, host=reply.host, outcome=reply.outcome)


def _cap_context(device):
    identity = connection_identity(device)
    if connection(device) != "shed":
        return identity, None
    if not shed.legacy_ready:
        return None
    try:
        return identity, ssh_target()
    except (OSError, ValueError):
        return None


def released_manual_actions(device):
    return frozenset(action_family(device["kind"], connection(device)))


def cached_actions(device):
    record = _capabilities.get(device["id"])
    if record is None:
        return frozenset()
    expiry, identity, actions = record
    if expiry <= monotonic() or identity != _cap_context(device):
        _capabilities.pop(device["id"], None)
        return frozenset()
    return actions & released_manual_actions(device)


async def _managed_exchange(device, action, target):
    if connection(device) == "openssh":
        return await invoke_windows(device, action)
    try:
        rc, raw = await shed.invoke(VM_COMMANDS[action], expected_target=target)
        if rc == 0:
            return _managed_reply(action, raw, "shed-vm", VM_ACTIONS)
        if rc == 65 and not raw.strip():
            return WireFailure("receiver_disabled")
    except OSError:
        pass
    return WireFailure("ssh_failed")


async def probe_actions(device):
    released = released_manual_actions(device)
    if not released:
        return frozenset()
    context = _cap_context(device)
    if context is None:
        return frozenset()
    result = await _managed_exchange(device, "capabilities", context[1])
    actions = result.actions & released if isinstance(result, WireCapabilities) else frozenset()
    _capabilities[device["id"]] = monotonic() + CAPABILITIES_TTL, context, actions
    return actions


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
async def pc_device_work_status(device_id: str) -> dict:
    """Lees werkstatus waar een toestel een geverifieerde bron heeft. De Shed-VM deelt de Shed-bron."""
    if device_id != "shed":
        try:
            device = REGISTRY.device(device_id)
        except (OSError, ValueError):
            return {"device_id": device_id, "outcome": "registry_unavailable"}
        if device is None:
            return {"device_id": device_id, "outcome": "unknown_device"}
        if device["kind"] != "vm" or connection(device) != "shed":
            return {"device_id": device_id, "outcome": "not_supported"}
    return {"device_id": device_id, "scope": "shed", **await shed.shed_work_status()}


@app.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False))
async def pc_device_power(device_id: str, action: str, check_only: bool = False) -> PowerResult:
    """Controleer met check_only=true. Voer anders expliciet start, sleep, shutdown, restart, hibernate, pause of resume uit."""
    reply = await _dispatch_power(device_id, action, check_only)
    reason = reply.outcome
    if reason in {"ready", "legacy_shutdown_checked_on_request"}:
        outcome = "ready"
    elif reason in {"already_ready", "wake_verified_ready"}:
        outcome = "executed"
    elif reason.endswith("_requested") or reason in {
        "uncertain_do_not_retry", "backup_queued", "backup_already_pending", "host_shutdown_requested_after_retry",
        "host_online_vm_not_ready", "host_last_online_now_unconfirmed", "wake_sent_no_status_after_45s",
    }:
        outcome = "requested"
    elif reason in {"action_not_supported", "unknown_device"}:
        outcome = "not_supported"
    else:
        outcome = "refused"
    return PowerResult(**reply.model_dump(exclude={"outcome"}), action=action, check_only=check_only,
                       outcome=outcome, reason=reason)


async def _dispatch_power(device_id, action, check_only):
    if action not in get_args(DevicePowerAction):
        return DeviceReply(device_id=device_id, outcome="action_not_supported")
    if device_id == "shed":
        if action == "sleep":
            return DeviceReply(device_id=device_id, **await shed.request_manual_sleep(check_only=check_only))
        if action in ("start", "shutdown"):
            request = shed.shed_start if action == "start" else shed.shed_shutdown
            reply = await request(check_only=check_only)
            return DeviceReply(device_id=device_id, **reply.model_dump())
        return DeviceReply(device_id=device_id, outcome="action_not_supported")
    if action == "shutdown":
        return await pc_device_shutdown(device_id, check_only=check_only)
    if action == "start":
        return DeviceReply(device_id=device_id, outcome="action_not_supported")
    return await request_device_power(device_id, action, check_only=check_only)


async def request_device_power(device_id: str, action: PowerAction, *, check_only=False) -> DeviceReply:
    try:
        device = REGISTRY.device(device_id)
        if device is None:
            return DeviceReply(device_id=device_id, outcome="unknown_device")
        family = action_family(device["kind"], connection(device))
        if action not in family:
            return DeviceReply(device_id=device_id, outcome="action_not_supported")
        if action not in released_manual_actions(device) or action not in device.get("power_actions", []):
            return DeviceReply(device_id=device_id, outcome="action_disabled")
        lock = shed.lock if device["kind"] == "vm" else LOCK
        if lock.locked():
            return DeviceReply(device_id=device_id, outcome="power_in_progress")
        async with lock:
            context = _cap_context(device)
            if context is None or action not in await probe_actions(device):
                return DeviceReply(device_id=device_id, outcome="action_not_verified")
            if connection(device) == "shed":
                blockers = await shed.work_blockers()
                if blockers:
                    return DeviceReply(device_id=device_id, outcome="work_blocks_action", blockers=blockers)
            if REGISTRY.device(device_id) != device or _cap_context(device) != context:
                return DeviceReply(device_id=device_id, outcome="blocked_device_changed")
            if check_only:
                return DeviceReply(device_id=device_id, outcome="ready")
            _capabilities.pop(device_id, None)
            result = await _managed_exchange(device, action, context[1])
            if isinstance(result, WireFailure):
                reason = "receiver_refused_action" if result.detail == "receiver_disabled" else "uncertain_do_not_retry"
                return DeviceReply(device_id=device_id, outcome=reason, detail=result.detail)
            return DeviceReply(device_id=device_id, host=result.host, outcome=result.outcome)
    except (OSError, ValueError):
        return DeviceReply(device_id=device_id, outcome="registry_unavailable")


async def pc_device_shutdown(device_id: str, *, check_only=False) -> DeviceReply:
    """Sluit één Windows-pc netjes af op expliciet verzoek. Voor de Shed blijft shed_shutdown bestaan."""
    if device_id == "shed":
        return DeviceReply(device_id=device_id, outcome="use_shed_shutdown")
    if device_id != "desktop":
        return DeviceReply(device_id=device_id, outcome="unknown_device")
    if LOCK.locked():
        return DeviceReply(device_id=device_id, outcome="shutdown_in_progress")
    async with LOCK:
        device, error = _windows_device(device_id)
        if device is None:
            return DeviceReply(device_id=device_id, outcome=error or "unknown_device")
        if not device["allow_shutdown"]:
            return DeviceReply(device_id=device_id, outcome="shutdown_disabled")
        status = await invoke_windows(device, "status")
        if status != WireReply("online", "checked"):
            detail = status.detail if isinstance(status, WireFailure) else None
            return DeviceReply(device_id=device_id, outcome="blocked_status_not_verified", detail=detail)
        if _windows_device(device_id) != (device, None):
            return DeviceReply(device_id=device_id, outcome="blocked_device_changed")
        authorization = await invoke_windows(device, "poweroff-check")
        legacy = authorization == WireFailure("receiver_check_unsupported")
        if authorization != WireReply("online", "shutdown_allowed") and not legacy:
            detail = authorization.detail if isinstance(authorization, WireFailure) else None
            reason = "shutdown_disabled_on_windows" if detail == "receiver_disabled" else "shutdown_not_verified"
            return DeviceReply(device_id=device_id, outcome=reason, detail=detail)
        if _windows_device(device_id) != (device, None):
            return DeviceReply(device_id=device_id, outcome="blocked_device_changed")
        if check_only:
            outcome = "legacy_shutdown_checked_on_request" if legacy else "ready"
            return DeviceReply(device_id=device_id, host="online", outcome=outcome)
        reply = await invoke_windows(device, "poweroff")
        if not isinstance(reply, WireReply):
            detail = reply.detail if isinstance(reply, WireFailure) else None
            if detail == "receiver_disabled":
                return DeviceReply(device_id=device_id, outcome="shutdown_disabled_on_windows", detail=detail)
            diagnostic = reply.windows_diagnostic if isinstance(reply, WireFailure) else None
            return DeviceReply(device_id=device_id, outcome="uncertain_do_not_retry",
                               detail=detail, windows_diagnostic=diagnostic)
        return DeviceReply(device_id=device_id, host=reply.host, outcome=reply.outcome)
