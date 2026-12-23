import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("work", Path(__file__).resolve().parents[1] / "receivers/shed_work/shed-work.py")
work = importlib.util.module_from_spec(spec)
spec.loader.exec_module(work)


def test_codex_turn_and_open_idle_cli(tmp_path):
    process = tmp_path / "123"
    fds = process / "fd"
    fds.mkdir(parents=True)
    (process / "cmdline").write_bytes(b"codex\0")
    log_root = tmp_path / ".codex/sessions"
    log_root.mkdir(parents=True)
    log = log_root / "rollout-test.jsonl"
    with patch.object(work, "HOME", tmp_path):
        assert work.codex_process(process) == "idle"
        (fds / "42").symlink_to(log)
        for event, expected in (("task_started", "active"), ("task_complete", "idle")):
            with log.open("a") as out:
                out.write(json.dumps({"type": "event_msg", "payload": {"type": event}}) + "\n")
            assert work.codex_process(process) == expected
        log.write_text("invalid")
        assert work.checked(work.codex_process, process) == "unknown"


def test_gemini_cli_and_pid_reuse(tmp_path):
    with patch.object(work, "markers", return_value=tmp_path):
        process = Path("/proc/321")
        assert work.gemini_process("agy", process, "1234") == "unknown"
        for state in ("idle", "active", "idle"):
            (tmp_path / "agy-321-1234-first.state").write_text(state)
            assert work.gemini_process("agy", process, "1234") == state
        (tmp_path / "agy-321-1234-second.state").write_text("active")
        assert work.gemini_process("agy", process, "1234") == "active"
        assert work.gemini_process("agy", process, "1235") == "unknown"


def test_antigravity_waiting_before_its_first_turn(tmp_path):
    process = tmp_path / "321"
    fds = process / "fd"
    fds.mkdir(parents=True)
    (fds / "0").symlink_to("/dev/pts/6")
    (process / "cmdline").write_bytes(b"agy\0")
    log_dir = tmp_path / ".gemini/antigravity-cli/log"
    log_dir.mkdir(parents=True)
    log = log_dir / "cli-20261223_125506.log"
    (fds / "1").symlink_to(log)
    (fds / "2").symlink_to(log)
    startup = (
        "I server.go:4028] Starting language server process with pid 321\n"
        "I server.go:4104] Language server version: 1.6.3\n"
        "I terminal_info_manager.go:636] Terminal detection: TERM=xterm\n"
        "I hooks_manager.go:151] loaded 1 named hooks from 1 hooks.json file(s)\n"
    )
    with patch.object(work, "HOME", tmp_path), patch.object(work, "markers", return_value=tmp_path), \
            patch.object(work, "process_stat", return_value=("agy", "S", 1, "1234")):
        log.write_text(startup)
        assert work.gemini_process("agy", process, "1234") == "idle"
        assert work.gemini_process("agy", process, "1235") == "unknown"
        log.write_text(startup.replace("pid 321", "pid 3210"))
        assert work.gemini_process("agy", process, "1234") == "unknown"
        log.write_text(startup.replace("1.6.3", "1.6.4"))
        assert work.gemini_process("agy", process, "1234") == "unknown"
        log.write_text(startup + "I conversation_manager.go:1941] Forwarding user message\n")
        assert work.gemini_process("agy", process, "1234") == "unknown"
        marker = tmp_path / "agy-321-1234-first.state"
        marker.write_text("active")
        assert work.gemini_process("agy", process, "1234") == "active"
        log.write_text(startup)
        assert work.gemini_process("agy", process, "1234") == "active"
        marker.write_text("idle")
        assert work.gemini_process("agy", process, "1234") == "idle"
        marker.unlink()
        (process / "cmdline").write_bytes(b"agy\0--print\0")
        assert work.gemini_process("agy", process, "1234") == "unknown"


def test_mao_task_records(tmp_path):
    import socket

    bridge = tmp_path / ".local/share/relay/server/bridge"
    task_dir = bridge / "tasks"
    task_dir.mkdir(parents=True)
    store = task_dir / "tasks.json"
    with patch.object(work, "HOME", tmp_path), socket.socket(socket.AF_UNIX) as wire:
        assert work.mao_task_state() == "unknown"
        wire.bind(str(bridge / "bridge.sock"))
        assert work.checked(work.mao_task_state) == "unknown"
        wire.listen()
        for state, pasted, closed, expected in (
            ("queued", None, None, "idle"),
            ("delivered", None, None, "idle"),
            ("delivered", 1, None, "active"),
            ("delivered", 1, 2, "idle"),
            ("completed", 1, None, "idle"),
            ("unrecognized", 1, None, "unknown"),
        ):
            store.write_text(json.dumps({"schema_version": 1, "tasks": [{
                "delivery": {"state": state}, "pasted_at_ms": pasted, "turn_closed_at_ms": closed,
            }]}))
            assert work.mao_task_state() == expected


def test_unmanaged_waiting_cli_is_not_a_job(tmp_path):
    with patch.object(work, "local_processes", return_value=[
        (tmp_path, name, "1") for name in ("claude", "opencode", "sshd", "grok")
    ]), patch.object(work, "mao_task_state", return_value="idle"):
        assert work.agent_status() == dict.fromkeys(work.AGENT_SOURCES, "idle")
