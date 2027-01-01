#!/usr/bin/python3
"""Fixed Shed suspend receiver with an idle and workload interlock."""

import fcntl
import json
import os
import pwd
import re
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import time

ID = "shed"
SOCKET = "/run/pc-mcp-shed-suspend.sock"
WORK = Path("/run/pc-mcp-shed-work")
LEDGER = Path("/run/pc-mcp-shed-guided-ledger")
PI4 = "192.168.0.4"
PI5 = "192.168.0.3"
GUIDED_COMMANDS = {"guided-capabilities", "guided-sleep"}
LAB_COMMANDS = {
    "manual-capabilities": "manual", "manual-sleep": "manual",
    "automatic-capabilities": "automatic", "automatic-sleep": "automatic",
}
WIRE_COMMANDS = {"report", *GUIDED_COMMANDS, *LAB_COMMANDS}
CAPABILITY_COMMANDS = {"capabilities", "guided-capabilities", "manual-capabilities", "automatic-capabilities"}
SOURCES = ("mao", "codex", "gemini", "antigravity", "backups")
MAO_RETIREMENT = Path("/etc/pc-mcp-shed-mao-retired")
CONFIRMED_SOURCES = ("mao", "codex", "backups")
MAX_AGE = 10
CHECK_ERRORS = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)
BUS = (
    "/usr/bin/busctl", "--system", "--allow-interactive-authorization=no",
    "call", "org.freedesktop.login1", "/org/freedesktop/login1",
    "org.freedesktop.login1.Manager",
)
USER_SESSION_CLASSES = {"user", "user-early", "user-light", "user-early-light"}
SERVICE_SESSION_CLASSES = {"manager", "manager-early"}


def read_json(argv):
    return json.loads(subprocess.check_output(argv, timeout=1.0, stderr=subprocess.DEVNULL))


def secure_open(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        os.close(fd)
        raise ValueError("untrusted state")
    return os.fdopen(fd, "rb")


def mao_retired():
    try:
        with secure_open(MAO_RETIREMENT) as policy:
            return policy.read(9) == b"retired\n"
    except (OSError, ValueError):
        return False


def work_status(data, boot_id, now, *, retirement=False):
    states = dict.fromkeys((*SOURCES, "t3") if retirement else SOURCES, "unknown")
    if not isinstance(data, dict) or data.get("boot_id") != boot_id:
        return states
    for name in states:
        record = data.get(name)
        if not isinstance(record, dict) or set(record) != {"state", "checked_at"}:
            continue
        checked = record["checked_at"]
        if type(checked) not in (int, float) or not 0 <= checked <= now:
            continue
        state = record["state"]
        if state in ("active", "idle") or (retirement and name == "mao" and state == "retired"):
            states[name] = state if now - checked <= MAX_AGE else "stale"
    return states


def idle_sessions(sessions, exempt=()):
    if not isinstance(sessions, list):
        return False
    for session in sessions:
        if session["class"] in SERVICE_SESSION_CLASSES:
            continue
        if session["class"] not in USER_SESSION_CLASSES:
            return False
        session_id = session.get("session")
        if session["user"] == "deluka" and (session_id in exempt or session.get("idle") is True):
            continue
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
            return False
        properties = session_properties(session_id)
        if properties.get("Remote") != "yes" or properties.get("Service") != "sshd":
            return False
    return True


def inhibitor_blocker(reply):
    if reply["type"] != "a(ssssuu)" or len(reply["data"]) != 1:
        return "inhibitors_unverified"
    rows = reply["data"][0]
    if not isinstance(rows, list):
        return "inhibitors_unverified"
    for row in rows:
        if len(row) != 6 or not isinstance(row[0], str) or row[3] not in {"delay", "block", "block-weak"}:
            return "inhibitors_unverified"
        if "sleep" in row[0].split(":") and row[3] != "delay":
            return "sleep_inhibitor"
    return None


def reply(command, allowed=False):
    if command == "capabilities":
        return 0, {"device_id": ID, "protocol": 1, "actions": ["sleep"] if allowed else []}
    if command == "guided-capabilities":
        return 0, {"device_id": ID, "protocol": 1, "guided_sleep": allowed}
    if command in LAB_COMMANDS and command in CAPABILITY_COMMANDS:
        return 0, {"device_id": ID, "protocol": 1, f"{LAB_COMMANDS[command]}_sleep": allowed}
    return 65, None


def act(command, gate, suspend):
    if command == "status":
        return 0, {"device_id": ID, "host": "online", "outcome": "checked"}
    if command not in {"capabilities", "sleep", *GUIDED_COMMANDS, *LAB_COMMANDS}:
        return 64, None
    if not gate():
        return reply(command)
    if command in CAPABILITY_COMMANDS:
        return reply(command, allowed=True)
    try:
        suspend()
    except (OSError, subprocess.SubprocessError):
        return 1, None
    return 0, {"device_id": ID, "outcome": "sleep_requested"}


def session_properties(session):
    output = subprocess.check_output((
        "/usr/bin/loginctl", "show-session", session, "--no-pager",
        "-p", "Name", "-p", "Class", "-p", "Remote", "-p", "RemoteHost", "-p", "Service",
    ), text=True, timeout=1.0, stderr=subprocess.DEVNULL)
    return dict(line.split("=", 1) for line in output.splitlines())


def request_session(pid, *, allow_pi5_manual=False):
    result = read_json((BUS[0], "--json=short", *BUS[1:], "GetSessionByPID", "u", str(pid)))
    path, = result["data"]
    if result["type"] != "o" or not path.startswith("/org/freedesktop/login1/session/"):
        raise ValueError("unverified client session")
    prop = read_json((BUS[0], "--system", "--json=short", "get-property", "org.freedesktop.login1",
                      path, "org.freedesktop.login1.Session", "Id"))
    session = prop["data"]
    if prop["type"] != "s" or not re.fullmatch(r"[A-Za-z0-9_-]+", session):
        raise ValueError("unverified client session")
    values = session_properties(session)
    remote = values.get("RemoteHost")
    peers = (PI4, PI5) if allow_pi5_manual else (PI4,)
    if remote not in peers or values != {
        "Name": "deluka", "Class": "user", "Remote": "yes", "RemoteHost": remote, "Service": "sshd",
    }:
        raise ValueError("unverified sleep client SSH session")
    return remote


def read_state(name):
    with secure_open(WORK / name) as state:
        return json.loads(state.read(4097))


def guided_lease(data, boot_id, now):
    fields = {"boot_id", "operator_session", "checked_at", "verified_idle", "admission_paused", "id"}
    if set(data) - {"operator_transport"} != fields or data.get("operator_transport", "console") not in {"console", "ssh"}:
        return False
    return (
        data["boot_id"] == boot_id and isinstance(data["verified_idle"], list)
        and sorted(data["verified_idle"]) == sorted(CONFIRMED_SOURCES)
        and data["admission_paused"] is True
        and bool(re.fullmatch(r"[A-Za-z0-9_-]+", data["operator_session"]))
        and bool(re.fullmatch(r"[a-f0-9]{32}", data["id"]))
        and type(data["checked_at"]) in (int, float)
        and 0 <= now - data["checked_at"] <= 90
    )


def valid_operator_session(values, transport):
    if values.get("Name") != "deluka" or values.get("Class") != "user":
        return False
    if transport == "console":
        return values.get("Remote") == "no"
    return (
        transport == "ssh" and values.get("Remote") == "yes"
        and values.get("Service") == "sshd" and bool(values.get("RemoteHost"))
    )


def guided_release(boot_id):
    try:
        record = read_state("guided.json")
    except FileNotFoundError:
        return None, "confirmation_required"
    if not guided_lease(record, boot_id, time.monotonic()):
        return None, "confirmation_expired_or_invalid"
    if (LEDGER / record["id"]).exists():
        return None, "confirmation_used"
    operator = session_properties(record["operator_session"])
    if not valid_operator_session(operator, record.get("operator_transport", "console")):
        return None, "operator_session_unverified"
    return record, None


def sleep_evaluation(peer_pid=None, *, report=False, guided=False):
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    try:
        work = read_state("status.json")
    except CHECK_ERRORS:
        work = None

    record = None
    guided_blockers = []
    if guided or report:
        try:
            record, blocker = guided_release(boot_id)
        except CHECK_ERRORS:
            blocker = "confirmation_unverified"
        if blocker:
            guided_blockers.append(blocker)
        if record is not None and not report:
            try:
                request_session(peer_pid)
            except CHECK_ERRORS:
                guided_blockers.append("pi4_session_unverified")
    exempt = (record["operator_session"],) if record is not None else ()

    common = []
    try:
        inhibitors = read_json((BUS[0], "--json=short", *BUS[1:], "ListInhibitors"))
        if blocker := inhibitor_blocker(inhibitors):
            common.append(blocker)
    except CHECK_ERRORS:
        common.append("inhibitors_unverified")
    try:
        result = read_json((BUS[0], "--json=short", *BUS[1:], "CanSuspend"))
        if result != {"type": "s", "data": ["yes"]}:
            common.append("suspend_unavailable")
    except CHECK_ERRORS:
        common.append("suspend_unverified")
    automatic_blockers = []
    try:
        sessions = read_json(("/usr/bin/loginctl", "list-sessions", "--json=short"))
        if (not guided or report) and not idle_sessions(sessions):
            automatic_blockers.append("local_session_not_idle")
        if (guided or report) and not idle_sessions(sessions, exempt):
            guided_blockers.append("local_session_not_idle")
    except CHECK_ERRORS:
        common.append("sessions_unverified")
    states = work_status(work, boot_id, time.monotonic(), retirement=mao_retired())
    work_blockers = [
        f"{name}_{state}" for name, state in states.items()
        if state != "idle" and not (name == "mao" and state == "retired")
    ]
    automatic_blockers.extend(work_blockers)
    guided_blockers.extend(work_blockers)
    if record is not None and not guided_lease(record, boot_id, time.monotonic()):
        guided_blockers.append("confirmation_expired_or_invalid")
    return {
        "sources": states,
        "guided_blockers": guided_blockers + common,
        "automatic_blockers": automatic_blockers + common,
    }, record


def allowed(command, peer_pid):
    guided = command in GUIDED_COMMANDS
    mode = LAB_COMMANDS.get(command)
    if mode is not None:
        if mode == "manual":
            peer = request_session(peer_pid, allow_pi5_manual=True)
            route = "pi5" if peer == PI5 else "pi4"
        else:
            request_session(peer_pid)
            route = "pi4"
        with secure_open(Path(f"/etc/pc-mcp-{route}-{mode}-sleep")) as policy:
            if policy.read(9) != b"enabled\n":
                return False
    result, record = sleep_evaluation(peer_pid, guided=guided)
    if result["guided_blockers" if guided else "automatic_blockers"]:
        return False
    if mode == "automatic" and "t3" in result.get("sources", {}):
        return False
    if command == "guided-sleep":
        # Consume before submitting the request. An ambiguous result cannot re-use the release.
        with (LEDGER / record["id"]).open("x"):
            pass
    return True


def suspend():
    subprocess.run((*BUS, "Suspend", "b", "false"), check=True, timeout=4,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def dispatch(command, peer_pid=None):
    if command not in {"capabilities", *WIRE_COMMANDS}:
        return (64, None)
    try:
        info = WORK.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted work directory")
        with secure_open(WORK / "interlock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if command == "report":
                return 0, sleep_evaluation(report=True)[0]
            return act(command, lambda: allowed(command, peer_pid), suspend)
    except CHECK_ERRORS:
        if command == "report":
            return 0, {
                "sources": dict.fromkeys(SOURCES, "unknown"),
                "guided_blockers": ["interlock_unavailable"],
                "automatic_blockers": ["interlock_unavailable"],
            }
        return reply(command)


def serve():
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        return 1
    with socket.socket(fileno=3) as listener:
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(1.0)
                try:
                    pid, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != pwd.getpwnam("deluka").pw_uid:
                        continue
                    with conn.makefile("rb") as wire:
                        line = wire.readline(33)
                    if len(line) > 32 or not line.endswith(b"\n"):
                        continue
                    command = line[:-1].decode("ascii")
                    if command not in WIRE_COMMANDS:
                        continue
                    result = dispatch(command, pid)
                    conn.sendall(json.dumps(result, separators=(",", ":")).encode("ascii") + b"\n")
                except (OSError, ValueError):
                    continue


def client(command):
    if command not in WIRE_COMMANDS:
        return 64
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(7.5)
            conn.connect(SOCKET)
            conn.sendall(command.encode("ascii") + b"\n")
            with conn.makefile("rb") as reply_stream:
                code, payload = json.loads(reply_stream.readline(1024))
    except (OSError, ValueError, TypeError):
        # A lost reply can also mean the host has already begun to suspend.
        return 75
    if payload is not None:
        print(json.dumps(payload, separators=(",", ":")))
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        sys.exit(serve())
    if sys.argv[1:] == ["report"]:
        sys.exit(client("report"))
    if not sys.argv[1:]:
        command = os.environ.get("SSH_ORIGINAL_COMMAND")
        sys.exit(client(command) if command in WIRE_COMMANDS else 64)
    sys.exit(64)
