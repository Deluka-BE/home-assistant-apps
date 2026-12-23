#!/usr/bin/python3
"""Read live work on Shed and publish a boot-scoped status for the receiver."""

import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time

PROC = Path("/proc")
BOOT = PROC / "sys/kernel/random/boot_id"
WORK = Path("/run/pc-mcp-shed-work")
HOME = Path("/home/deluka")
RESULTS = {"active", "idle", "unknown"}
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError)
AGENT_SOURCES = ("mao", "codex", "gemini", "antigravity")
BACKUPS = {"borg", "borgmatic", "duplicacy", "duplicity", "kopia", "rclone",
           "restic", "rsnapshot", "rsync", "proxmox-backup-client", "dpkg-db-backup"}
GEMINI_EVENTS = {
    "SessionStart": "idle", "BeforeAgent": "active", "AfterAgent": "idle",
    "SessionEnd": "idle", "PreInvocation": "active", "PreToolUse": "active", "Stop": "idle",
}
SESSION_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}")
AGY_LOG_LIMIT = 1024 * 1024


def combine(states):
    values = set(states)
    if "active" in values:
        return "active"
    return "unknown" if "unknown" in values else "idle"


def process_stat(path):
    # The comm field can contain spaces and parentheses.
    left, right = (path / "stat").read_text().rsplit(")", 1)
    fields = right.split()
    return left.split("(", 1)[1], fields[0], int(fields[1]), fields[19]


def process_args(path):
    return [os.fsdecode(arg) for arg in (path / "cmdline").read_bytes().split(b"\0") if arg]


def gemini_kind(name, args):
    if name in {"agy", "gemini"}:
        return name
    if name == "node" and any(Path(arg).name == "gemini.js" for arg in args[1:3]):
        return "gemini"
    return None


def local_processes():
    for path in PROC.iterdir():
        if not path.name.isdecimal():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            name, state, _, start = process_stat(path)
            if state != "Z":
                yield path, name, start
        except FileNotFoundError:
            continue


def codex_log_state(path):
    with path.open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        start = max(0, end - 1024 * 1024)
        stream.seek(start)
        if start:
            stream.readline()
        lines = stream.read().splitlines()
    for line in reversed(lines):
        entry = json.loads(line)
        if entry["type"] != "event_msg":
            continue
        event = entry["payload"]["type"]
        if event == "task_started":
            return "active"
        if event in {"task_complete", "turn_aborted"}:
            return "idle"
    return "unknown" if start else "idle"


def codex_process(path):
    args = process_args(path)
    if not args:
        return "unknown"
    logs = set()
    for fd in (path / "fd").iterdir():
        try:
            location = Path(os.readlink(fd))
        except FileNotFoundError:
            continue
        if location.is_relative_to(HOME / ".codex/sessions") and location.name.startswith("rollout-"):
            # Read through the live descriptor, including a rollout that was renamed or removed.
            logs.add(fd)
    if not logs and len(args) > 1 and args[1] in {"exec", "e"}:
        return "unknown"
    return combine(codex_log_state(log) for log in logs)


def markers():
    return Path(f"/run/user/{os.getuid()}/pc-mcp-shed-work")


def marker_prefix(kind, path, start):
    return f"{kind}-{path.name}-{start}-"


def gemini_process(kind, path, start):
    directory = markers()
    pattern = marker_prefix(kind, path, start) + "*.state"
    records = list(directory.glob(pattern))
    if not records and kind == "agy":
        waiting = checked(agy_waiting_state, path, start)
        # A lifecycle hook can create the first marker while we read the log.
        records = list(directory.glob(pattern))
        if not records:
            return waiting
    if not records:
        return "unknown"
    return combine(
        checked(marker_state, record)
        for record in records
    )


def agy_waiting_state(path, start):
    # This fallback covers the default terminal UI before its first conversation.
    # A print job, a resumed/remote session, or a CLI without its own log needs hooks.
    if process_args(path) not in (["agy"], [str(HOME / ".local/bin/agy")]):
        return "unknown"
    if not os.readlink(path / "fd/0").startswith("/dev/pts/"):
        return "unknown"
    log_dir = HOME / ".gemini/antigravity-cli/log"
    logs = {}
    for fd in (path / "fd").iterdir():
        try:
            target = Path(os.readlink(fd))
        except FileNotFoundError:
            continue
        if target.parent == log_dir and re.fullmatch(r"cli-\d{8}_\d{6}\.log", target.name):
            logs[target] = fd
    if len(logs) != 1:
        return "unknown"
    descriptor = os.open(next(iter(logs.values())), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return "unknown"
        log = stream.read(AGY_LOG_LIMIT + 1)
    if len(log) > AGY_LOG_LIMIT or not log.endswith(b"\n") or process_stat(path)[3] != start:
        return "unknown"

    # agy 1.6.3 opens the log at startup, before the UI can start a turn.
    # Once the log shows conversation activity, rely solely on lifecycle markers.
    startup = rb"server\.go:\d+\] Starting language server process with pid " + path.name.encode("ascii")
    if (
        re.search(startup + rb"\n", log)
        and re.search(rb"server\.go:\d+\] Language server version: 1\.6\.3\n", log)
        and re.search(rb"terminal_info_manager\.go:\d+\] Terminal detection: ", log)
        and re.search(rb"hooks_manager\.go:\d+\] loaded [1-9]\d* named hooks? from ", log)
        and not re.search(rb"(conversation_manager|input_loop|latency_breakdown)\.go:\d+\]", log)
    ):
        return "idle"
    return "unknown"


def marker_state(record):
    state = record.read_text().strip()
    return state if state in RESULTS else "unknown"


def mao_task_state():
    bridge = HOME / ".local/share/relay/server/bridge"
    if not (bridge / "bridge.sock").is_socket():
        return "unknown"
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(0.25)
        connection.connect(str(bridge / "bridge.sock"))
    data = json.loads((bridge / "tasks/tasks.json").read_bytes())
    if data["schema_version"] != 1 or not isinstance(data["tasks"], list):
        return "unknown"
    return combine(checked(mao_record_state, task) for task in data["tasks"])


def mao_record_state(task):
    state = task["delivery"]["state"]
    if state in {"completed", "failed", "cancelled"}:
        return "idle"
    if task.get("turn_closed_at_ms") is not None:
        return "idle"
    if state in {"queued", "delivered"}:
        return "active" if state == "delivered" and task.get("pasted_at_ms") is not None else "idle"
    return "unknown"


def checked(probe, *args):
    try:
        return probe(*args)
    except ERRORS:
        return "unknown"


def agent_status():
    states = {name: [] for name in AGENT_SOURCES}
    states["mao"].append(checked(mao_task_state))
    for path, name, start in local_processes():
        if name == "codex":
            states["codex"].append(checked(codex_process, path))
        elif name == "agy":
            states["antigravity"].append(checked(gemini_process, name, path, start))
        elif name == "gemini":
            states["gemini"].append(checked(gemini_process, name, path, start))
        elif name == "node":
            try:
                if gemini_kind(name, process_args(path)):
                    states["gemini"].append(checked(gemini_process, "gemini", path, start))
            except FileNotFoundError:
                continue
            except PermissionError:
                states["gemini"].append("unknown")
    return {name: combine(values) for name, values in states.items()}


def backup_status():
    active = subprocess.check_output(
        ("/usr/bin/systemctl", "show", "--property=ActiveState", "--value", "dpkg-db-backup.service"),
        text=True, timeout=1,
    ).strip()
    if active in {"active", "activating", "reloading", "deactivating"}:
        return "active"
    if active not in {"inactive", "failed"}:
        return "unknown"
    for path in PROC.iterdir():
        if not path.name.isdecimal():
            continue
        try:
            name, state, parent, _ = process_stat(path)
            if state == "Z" or name not in BACKUPS:
                continue
            if name == "rclone" and any(
                arg in {"mount", "nfsmount", "rcd", "serve"} for arg in process_args(path)[1:]
            ):
                continue
            if name == "rsync" and "--daemon" in process_args(path):
                try:
                    if process_stat(PROC / str(parent))[0] != "rsync":
                        continue
                except FileNotFoundError:
                    continue
            return "active"
        except FileNotFoundError:
            continue
    return "idle"


def write_atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(value)
            file.flush()
            temporary.chmod(0o644)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def gemini_hook():
    event = json.load(sys.stdin)
    state = GEMINI_EVENTS[event["hook_event_name"] if "hook_event_name" in event else event["hookEventName"]]
    session = event.get("session_id") or event.get("conversationId")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("Invalid Gemini session")
    pid = os.getppid()
    while pid > 1:
        path = PROC / str(pid)
        name, _, pid, start = process_stat(path)
        if kind := gemini_kind(name, process_args(path)):
            directory = markers()
            directory.mkdir(mode=0o700, exist_ok=True)
            write_atomic(directory / (marker_prefix(kind, path, start) + session + ".state"), state)
            print("{}")
            return
    raise ValueError("Gemini hook has no live CLI ancestor")


def collect():
    states = dict.fromkeys(AGENT_SOURCES, "unknown")
    try:
        result = json.loads(subprocess.check_output(
            ("/usr/sbin/runuser", "-u", "deluka", "--", "/usr/bin/python3", "-I", __file__, "agents"),
            timeout=2, stderr=subprocess.DEVNULL,
        ))
        for name in states:
            if result[name] in RESULTS:
                states[name] = result[name]
    except ERRORS:
        pass
    return {**states, "backups": checked(backup_status)}


def publish():
    if os.getuid() != 0:
        return 64
    boot_id = BOOT.read_text().strip()
    while True:
        checked_at = time.monotonic()
        states = collect()
        payload = {"boot_id": boot_id, **{
            name: {"state": state, "checked_at": checked_at} for name, state in states.items()
        }}
        with (WORK / "interlock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            write_atomic(WORK / "status.json", json.dumps(payload))
        time.sleep(2)


if __name__ == "__main__":
    if sys.argv[1:] == ["agents"]:
        print(json.dumps(agent_status()))
    elif sys.argv[1:] == ["hook"]:
        gemini_hook()
    elif sys.argv[1:] == ["publish"]:
        sys.exit(publish())
    elif sys.argv[1:] == ["backups"]:
        print(checked(backup_status))
    else:
        sys.exit(64)
