#!/usr/bin/python3
"""Read live work on Shed and publish a boot-scoped status for the receiver."""

import fcntl
from contextlib import closing
import grp
import json
import os
from pathlib import Path
import pwd
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

PROC = Path("/proc")
BOOT = PROC / "sys/kernel/random/boot_id"
WORK = Path("/run/pc-mcp-shed-work")
HOME = Path("/home/deluka")
MAO_RETIREMENT = Path("/etc/pc-mcp-shed-mao-retired")
RESULTS = {"active", "idle", "unknown"}
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError, sqlite3.Error)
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


def mao_task_state(*, retirement=False, processes=()):
    bridge = HOME / ".local/share/relay/server/bridge"
    if retirement:
        # A live or ambiguous MAO installation stays subject to its normal probe.
        if not any(name.startswith(("mao", "relay")) for _, name, _ in processes):
            try:
                with socket.socket(socket.AF_UNIX) as connection:
                    connection.settimeout(0.25)
                    connection.connect(str(bridge / "bridge.sock"))
            except (FileNotFoundError, ConnectionRefusedError):
                try:
                    tasks = mao_tasks(bridge)
                except FileNotFoundError:
                    tasks = []
                if all(
                    task["delivery"]["state"] in {"completed", "failed", "cancelled"}
                    or task.get("turn_closed_at_ms") is not None
                    for task in tasks
                ):
                    return "retired"
                return "unknown"
    if not (bridge / "bridge.sock").is_socket():
        return "unknown"
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(0.25)
        connection.connect(str(bridge / "bridge.sock"))
    return combine(checked(mao_record_state, task) for task in mao_tasks(bridge))


def mao_tasks(bridge):
    data = json.loads((bridge / "tasks/tasks.json").read_bytes())
    if type(data["schema_version"]) is not int or data["schema_version"] != 1 or not isinstance(data["tasks"], list):
        raise ValueError("unrecognized MAO task store")
    return data["tasks"]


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


def retirement_configured():
    try:
        with os.fdopen(os.open(MAO_RETIREMENT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as policy:
            info = os.fstat(policy.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                    and policy.read(9) == b"retired\n")
    except OSError:
        return False


T3_WORK_STATES = (
    ("orchestration_v2_projection_runs", "status", {"completed", "interrupted", "failed", "cancelled", "rolled_back"}),
    ("orchestration_v2_projection_nodes", "status", {"completed", "interrupted", "failed", "cancelled", "rolled_back"}),
    ("orchestration_v2_projection_subagents", "status", {"completed", "failed", "cancelled"}),
    ("orchestration_v2_projection_runtime_requests", "status", {"resolved", "cancelled", "dismissed"}),
    ("orchestration_v2_thread_launch_workflows", "status", {"completed", "failed", "cancelled"}),
    ("projection_thread_sessions", "status", {"idle", "ready", "stopped", "error"}),
    ("provider_session_runtime", "status", {"idle", "ready", "stopped", "error"}),
    ("workflow_runs", "status", {"completed", "stopped", "skipped", "cancelled"}),
    ("scheduled_tasks", "last_run_status", {"never", "succeeded", "failed"}),
    ("scheduled_task_webhook_pending", "state", set()),
)
T3_ACTIVE = {"preparing", "queued", "pending", "starting", "running", "waiting", "paused", "active"}
T3_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?"
                        r"(?:\+[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?")


def t3_database_state(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
        db.execute("BEGIN")
        projection = db.execute(
            "SELECT schema_version, last_sequence FROM orchestration_v2_projection_metadata "
            "WHERE projection_name = 'thread-projections'"
        ).fetchone()
        newest, = db.execute("SELECT max(sequence) FROM orchestration_v2_events").fetchone()
        if (not projection or projection[0] != 2 or type(projection[1]) is not int or projection[1] < 0
                or (newest is not None and projection[1] < newest)):
            return "unknown"
        states = []
        for table, column, terminal in T3_WORK_STATES:
            for value, in db.execute(f"SELECT DISTINCT {column} FROM {table}"):
                states.append("idle" if value in terminal else "active" if value in T3_ACTIVE else "unknown")
        if db.execute("SELECT 1 FROM scheduled_tasks WHERE last_run_queued = 1 LIMIT 1").fetchone():
            return "active"
        if db.execute("SELECT 1 FROM projection_thread_sessions WHERE active_turn_id IS NOT NULL LIMIT 1").fetchone():
            return "active"
        return combine(states)


def holds_database(process, database_stat):
    for fd in (process / "fd").iterdir():
        try:
            if os.path.samestat(fd.stat(), database_stat):
                return True
        except FileNotFoundError:
            continue
    return False


def private_group(uid):
    user = pwd.getpwuid(uid)
    group = grp.getgrgid(user.pw_gid)
    if set(group.gr_mem) <= {user.pw_name} and not any(
        member.pw_gid == group.gr_gid and member.pw_uid != uid for member in pwd.getpwall()
    ):
        return group.gr_gid
    return None


def managed_t3_executable(process, root, owner, group):
    if process.stat().st_uid != owner:
        return None
    proc_exe = process / "exe"
    executable = proc_exe.readlink()
    versions = root / "runtime/versions"
    if executable.name != "t3" or executable.parent.parent != versions or not T3_VERSION.fullmatch(executable.parent.name):
        return None
    for path in (root, root / "runtime", versions, executable.parent):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o002
                or (info.st_mode & 0o020 and info.st_gid != group)):
            return None
    info = executable.lstat()
    if (stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_mode & 0o100
            and not info.st_mode & 0o6022 and os.path.samestat(info, proc_exe.stat())):
        return info
    return None


def t3_state(processes):
    root = HOME / ".t3"
    database = root / "userdata/statev2.sqlite"
    owner = os.getuid()
    try:
        data_dir = database.parent.lstat()
        database_stat = database.lstat()
    except FileNotFoundError:
        return "unknown"
    if (not stat.S_ISDIR(data_dir.st_mode) or not stat.S_ISREG(database_stat.st_mode)
            or any(info.st_uid != owner or info.st_mode & 0o022 for info in (data_dir, database_stat))):
        return "unknown"
    group = private_group(owner)
    for path, name, started in processes:
        if name != "t3":
            continue
        try:
            executable = managed_t3_executable(path, root, owner, group)
            if executable is None or not holds_database(path, database_stat):
                continue
            state = t3_database_state(database)
            current = managed_t3_executable(path, root, owner, group)
            name, process_state, _, start = process_stat(path)
            if (current is not None and os.path.samestat(executable, current)
                    and name == "t3" and process_state != "Z" and start == started
                    and os.path.samestat(database_stat, database.lstat()) and holds_database(path, database_stat)):
                return state
        except FileNotFoundError:
            continue
    return "unknown"


def agent_status():
    retirement = retirement_configured()
    processes = list(local_processes())
    states = {name: [] for name in AGENT_SOURCES}
    for path, name, start in processes:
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
    result = {name: combine(values) for name, values in states.items()}
    if retirement:
        try:
            result["mao"] = mao_task_state(retirement=True, processes=processes)
        except ERRORS:
            result["mao"] = "unknown"
        result["t3"] = checked(t3_state, processes)
    else:
        result["mao"] = checked(mao_task_state)
    return result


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
    retirement = retirement_configured()
    if retirement:
        states["t3"] = "unknown"
    try:
        result = json.loads(subprocess.check_output(
            ("/usr/sbin/runuser", "-u", "deluka", "--", "/usr/bin/python3", "-I", __file__, "agents"),
            timeout=2, stderr=subprocess.DEVNULL,
        ))
        for name in states:
            if result[name] in RESULTS or (retirement and name == "mao" and result[name] == "retired"):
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
