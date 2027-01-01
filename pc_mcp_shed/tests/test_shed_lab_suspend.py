import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("shed_suspend", Path(__file__).resolve().parents[1] / "receivers/shed_lab/shed-suspend.py")
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)
publisher_spec = importlib.util.spec_from_file_location(
    "shed_work_marker", Path(__file__).resolve().parents[1] / "receivers/shed_work/shed-work.py"
)
publisher = importlib.util.module_from_spec(publisher_spec)
publisher_spec.loader.exec_module(publisher)


def work():
    return {"boot_id": "boot", **{name: {"checked_at": 95, "state": "idle"} for name in receiver.SOURCES}}


def sessions(idle=True, user="deluka"):
    return [{"class": "manager"}, {"class": "user", "user": user, "idle": idle}]


def inhibitors(mode="delay"):
    return {"type": "a(ssssuu)", "data": [[["sleep", "service", "reason", mode, 1000, 500]]]}


class SuspendTests(unittest.TestCase):
    def test_idle_sources(self):
        self.assertEqual(receiver.work_status(work(), "boot", 100), dict.fromkeys(receiver.SOURCES, "idle"))

    def test_retirement_requires_policy_fresh_mao_status_and_t3(self):
        state = work()
        state["mao"]["state"] = "retired"
        self.assertEqual(receiver.work_status(state, "boot", 100)["mao"], "unknown")
        self.assertEqual(receiver.work_status(state, "boot", 100, retirement=True)["t3"], "unknown")
        state["t3"] = {"state": "idle", "checked_at": 95}
        self.assertEqual(receiver.work_status(state, "boot", 100, retirement=True)["mao"], "retired")
        self.assertEqual(receiver.work_status(state, "boot", 106, retirement=True)["mao"], "stale")
        state["codex"]["state"] = "retired"
        self.assertEqual(receiver.work_status(state, "boot", 100, retirement=True)["codex"], "unknown")

    def test_retirement_marker_requires_kernel_verified_root_owner(self):
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "policy"
            target = Path(dirname) / "target"
            with patch.object(receiver, "MAO_RETIREMENT", path), patch.object(publisher, "MAO_RETIREMENT", path):
                read = lambda: (receiver.mao_retired(), publisher.retirement_configured())
                self.assertEqual(read(), (False, False))
                path.write_bytes(b"retired\n")
                path.chmod(0o644)
                is_root_owned = path.stat().st_uid == 0
                self.assertEqual(is_root_owned, os.getuid() == 0)
                self.assertEqual(read(), (is_root_owned, is_root_owned))
                path.chmod(0o664)
                self.assertEqual(read(), (False, False))
                path.chmod(0o644)
                path.write_bytes(b"retired\nextra")
                self.assertEqual(read(), (False, False))
                path.write_bytes(b"retired\n")
                path.rename(target)
                path.symlink_to(target)
                self.assertEqual(read(), (False, False))

    def test_profile_preserves_manual_work_gate_and_keeps_automatic_ineligible(self):
        from io import BytesIO

        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        now = receiver.time.monotonic()
        state = {"boot_id": boot, **{
            name: {"state": "idle", "checked_at": now} for name in (*receiver.SOURCES, "t3")
        }}
        state["mao"]["state"] = "retired"
        with patch.object(receiver, "mao_retired", return_value=True), \
                patch.object(receiver, "read_state", return_value=state), \
                patch.object(receiver, "request_session"), \
                patch.object(receiver, "secure_open", side_effect=lambda _: BytesIO(b"enabled\n")), \
                patch.object(receiver, "read_json", side_effect=lambda argv: (
                    inhibitors() if argv[-1] == "ListInhibitors"
                    else {"type": "s", "data": ["yes"]} if argv[-1] == "CanSuspend"
                    else sessions()
                )):
            self.assertTrue(receiver.allowed("manual-capabilities", 123))
            self.assertFalse(receiver.allowed("automatic-capabilities", 123))
            for name in ("t3", "codex", "gemini", "antigravity", "backups"):
                for status in ("active", "unknown"):
                    state[name]["state"] = status
                    self.assertFalse(receiver.allowed("manual-capabilities", 123))
                state[name]["state"] = "idle"

    def test_work_or_unknown_refuses_capability_and_action(self):
        for case in ("active", "unknown", "stale", "future", "missing", "different_boot"):
            for name in receiver.SOURCES:
                with self.subTest(case=case, source=name):
                    state = work()
                    if case in {"active", "unknown"}:
                        state[name]["state"] = case
                    elif case == "missing":
                        del state[name]
                    elif case == "different_boot":
                        state["boot_id"] = "previous"
                    else:
                        state[name]["checked_at"] = 89 if case == "stale" else 101
                    suspend = Mock()
                    gate = lambda: all(value == "idle" for value in receiver.work_status(state, "boot", 100).values())
                    self.assertEqual(receiver.act("capabilities", gate, suspend)[1]["actions"], [])
                    self.assertEqual(receiver.act("sleep", gate, suspend), (65, None))
                    suspend.assert_not_called()

    def test_logged_in_idle_user_and_delay_inhibitors(self):
        self.assertTrue(receiver.idle_sessions(sessions()))
        for s in (sessions(False), sessions("yes"), sessions(user="other"), [{"class": "unknown"}]):
            self.assertFalse(receiver.idle_sessions(s))
        self.assertIsNone(receiver.inhibitor_blocker(inhibitors()))
        for mode in ("block", "block-weak"):
            self.assertEqual(receiver.inhibitor_blocker(inhibitors(mode)), "sleep_inhibitor")
        self.assertEqual(receiver.inhibitor_blocker(inhibitors("unknown")), "inhibitors_unverified")

    def test_capability_is_read_only_even_when_allowed(self):
        suspend = Mock()
        code, result = receiver.act("capabilities", lambda: True, suspend)
        self.assertEqual((code, result["actions"]), (0, ["sleep"]))
        suspend.assert_not_called()

    def test_only_fixed_sleep_can_reach_the_suspend_function(self):
        suspend = Mock()
        for word in ("restart", "hibernate", "poweroff", "vm-pause", "sleep --ignore-inhibitors"):
            self.assertEqual(receiver.act(word, lambda: True, suspend), (64, None))
        suspend.assert_not_called()
        self.assertEqual(receiver.act("sleep", lambda: True, suspend)[0], 0)
        suspend.assert_called_once_with()

    def test_settled_failure_is_not_reported_as_refusal(self):
        suspend = Mock(side_effect=subprocess.TimeoutExpired("synthetic", 4))
        self.assertEqual(receiver.act("sleep", lambda: True, suspend), (1, None))
        suspend.assert_called_once_with()

    def test_missing_live_state_fails_closed(self):
        with patch.object(receiver, "WORK", Path("/run/nonexistent-pc-mcp-test")), patch.object(receiver, "suspend") as suspend:
            self.assertEqual(receiver.dispatch("capabilities")[1]["actions"], [])
            self.assertEqual(receiver.dispatch("guided-sleep"), (65, None))
            self.assertEqual(receiver.dispatch("sleep"), (64, None))
        suspend.assert_not_called()

    def test_guided_release_expiry_and_explicit_work_confirmation(self):
        record = {"boot_id": "boot", "operator_session": "c1", "checked_at": 95,
                  "verified_idle": ["mao", "codex", "backups"], "admission_paused": True,
                  "id": "a" * 32}
        self.assertTrue(receiver.guided_lease(record, "boot", 100))
        self.assertFalse(receiver.guided_lease(record, "boot", 186))
        self.assertFalse(receiver.guided_lease(dict(record, verified_idle=["mao"]), "boot", 100))
        self.assertFalse(receiver.guided_lease(dict(record, admission_paused=False), "boot", 100))

    def test_open_ssh_is_ignored_in_both_modes(self):
        values = [{"class": "user", "user": "deluka", "session": name, "idle": False}
                  for name in ("console", "pi4", "other-ssh")]
        def properties(session):
            return {"Remote": "no", "Service": "login"} if session == "console" else {
                "Remote": "yes", "Service": "sshd",
            }
        with patch.object(receiver, "session_properties", side_effect=properties):
            self.assertTrue(receiver.idle_sessions(values[1:]))
            self.assertTrue(receiver.idle_sessions([dict(values[2], user="other", idle=True)]))
            self.assertTrue(receiver.idle_sessions(values, ("console",)))
            self.assertFalse(receiver.idle_sessions(values))

    def test_operator_session_must_match_root_release_transport(self):
        console = {"Name": "deluka", "Class": "user", "Remote": "no"}
        ssh = {"Name": "deluka", "Class": "user", "Remote": "yes", "Service": "sshd",
               "RemoteHost": "192.168.0.29"}
        self.assertTrue(receiver.valid_operator_session(console, "console"))
        self.assertTrue(receiver.valid_operator_session(ssh, "ssh"))
        self.assertFalse(receiver.valid_operator_session(console, "ssh"))
        self.assertFalse(receiver.valid_operator_session(ssh, "console"))
        self.assertFalse(receiver.valid_operator_session(dict(ssh, Service="rlogin"), "ssh"))
        self.assertFalse(receiver.valid_operator_session(dict(ssh, RemoteHost=""), "ssh"))

    def test_guided_probe_never_consumes_release_and_request_consumes_once(self):
        record = {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                  "operator_session": "c1", "checked_at": receiver.time.monotonic(),
                  "verified_idle": list(receiver.CONFIRMED_SOURCES), "admission_paused": True,
                  "id": "b" * 32}
        status = {"boot_id": record["boot_id"], **{
            name: {"state": "idle", "checked_at": record["checked_at"]} for name in receiver.SOURCES
        }}
        operator = {"Name": "deluka", "Class": "user", "Remote": "no"}
        answers = [inhibitors(), {"type": "s", "data": ["yes"]}, sessions()]
        with tempfile.TemporaryDirectory() as dirname, patch.object(receiver, "LEDGER", Path(dirname)), \
                patch.object(receiver, "read_state", side_effect=lambda n: record if n == "guided.json" else status), \
                patch.object(receiver, "session_properties", return_value=operator), \
                patch.object(receiver, "request_session", return_value="c2"):
            with patch.object(receiver, "read_json", side_effect=answers * 3):
                self.assertTrue(receiver.allowed("guided-capabilities", 1000))
                self.assertFalse((Path(dirname) / record["id"]).exists())
                self.assertTrue(receiver.allowed("guided-sleep", 1000))
                self.assertFalse(receiver.allowed("guided-sleep", 1000))

    def test_guided_and_automatic_report_separate_blockers(self):
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        now = receiver.time.monotonic()
        state = {
            "boot_id": boot,
            "mao": {"state": "idle", "checked_at": now - receiver.MAX_AGE - 1},
            "codex": {"state": "unknown", "checked_at": now},
            "gemini": {"state": "idle", "checked_at": now},
            "antigravity": {"state": "idle", "checked_at": now},
            "backups": {"state": "active", "checked_at": now - receiver.MAX_AGE - 1},
        }
        with patch.object(receiver, "read_state", return_value=state), \
                patch.object(receiver, "guided_release", return_value=(None, "confirmation_required")), \
                patch.object(receiver, "read_json", side_effect=[
                    inhibitors("block"), {"type": "s", "data": ["yes"]}, sessions(),
                ]):
            report, _ = receiver.sleep_evaluation(report=True)
        self.assertEqual(report["sources"], {
            "mao": "stale", "codex": "unknown", "gemini": "idle", "antigravity": "idle", "backups": "stale",
        })
        self.assertEqual(set(report["guided_blockers"]), {
            "confirmation_required", "mao_stale", "codex_unknown", "backups_stale", "sleep_inhibitor",
        })
        self.assertEqual(set(report["automatic_blockers"]), {
            "mao_stale", "codex_unknown", "backups_stale", "sleep_inhibitor",
        })

    def test_unsettled_source_vetoes_guided_even_with_confirmation(self):
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        now = receiver.time.monotonic()
        record = {"operator_session": "c1"}
        for source in receiver.SOURCES:
            for state in ("active", "unknown", "stale"):
                status = {"boot_id": boot, **{
                    name: {"state": "idle", "checked_at": now} for name in receiver.SOURCES
                }}
                status[source] = {
                    "state": "idle" if state == "stale" else state,
                    "checked_at": now - receiver.MAX_AGE - 1 if state == "stale" else now,
                }
                with self.subTest(source=source, state=state), \
                        patch.object(receiver, "read_state", return_value=status), \
                        patch.object(receiver, "guided_release", return_value=(record, None)), \
                        patch.object(receiver, "guided_lease", return_value=True), \
                        patch.object(receiver, "request_session", return_value="c2"), \
                        patch.object(receiver, "read_json", side_effect=[
                            inhibitors(), {"type": "s", "data": ["yes"]}, sessions(),
                        ]):
                    self.assertFalse(receiver.allowed("guided-sleep", 123))

    def test_suspend_uses_no_interactive_authorization_and_no_override(self):
        with patch.object(receiver.subprocess, "run") as runner:
            receiver.suspend()
        self.assertIn("--allow-interactive-authorization=no", runner.call_args.args[0])
        self.assertEqual(runner.call_args.args[0][-3:], ("Suspend", "b", "false"))

    def test_lab_action_requires_verified_pi4_and_matching_root_authorization(self):
        from io import BytesIO

        with patch.object(receiver, "request_session") as peer, \
                patch.object(receiver, "secure_open", return_value=BytesIO(b"enabled\n")) as policy, \
                patch.object(receiver, "sleep_evaluation", return_value=({"automatic_blockers": []}, None)):
            self.assertTrue(receiver.allowed("manual-sleep", 123))
            peer.assert_called_once_with(123, allow_pi5_manual=True)
            policy.assert_called_once_with(Path("/etc/pc-mcp-pi4-manual-sleep"))
        with patch.object(receiver, "request_session") as peer, \
                patch.object(receiver, "secure_open", return_value=BytesIO(b"off\n")) as policy:
            self.assertFalse(receiver.allowed("automatic-sleep", 123))
            peer.assert_called_once_with(123)
            policy.assert_called_once_with(Path("/etc/pc-mcp-pi4-automatic-sleep"))

    def test_lab_receiver_rejects_work_even_with_persistent_authorization(self):
        from io import BytesIO

        for command in ("manual-sleep", "automatic-sleep"):
            for blocker in ("codex_active", "backups_active", "mao_unknown", "gemini_stale"):
                with self.subTest(command=command, blocker=blocker), patch.object(receiver, "request_session"), \
                        patch.object(receiver, "secure_open", return_value=BytesIO(b"enabled\n")), \
                        patch.object(receiver, "sleep_evaluation", return_value=({"automatic_blockers": [blocker]}, None)):
                    self.assertFalse(receiver.allowed(command, 123))

    def test_production_session_only_allowed_for_manual_and_keeps_identity_checks(self):
        remote = {"Name": "deluka", "Class": "user", "Remote": "yes",
                  "RemoteHost": receiver.PI5, "Service": "sshd"}
        answers = [{"type": "o", "data": ["/org/freedesktop/login1/session/c2"]},
                   {"type": "s", "data": "c2"}]
        with patch.object(receiver, "read_json", side_effect=answers * 4), \
                patch.object(receiver, "session_properties", side_effect=[
                    remote, remote, dict(remote, RemoteHost="192.168.0.99"), dict(remote, Name="other"),
                ]):
            self.assertEqual(receiver.request_session(123, allow_pi5_manual=True), receiver.PI5)
            with self.assertRaises(ValueError):
                receiver.request_session(123)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    receiver.request_session(123, allow_pi5_manual=True)

    def test_production_wrapper_only_forwards_manual_power(self):
        wrapper = Path(__file__).resolve().parents[1] / "receivers/shed_lab/pc-mcp-pi5-actions.sh"
        # Replace the receiver exec with a printer before exercising shell routing.
        original = wrapper.read_text()
        template = original.replace(
            "exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py",
            """exec /bin/bash -c 'printf "%s\\n" "$SSH_ORIGINAL_COMMAND"'""",
        )
        self.assertEqual(original.count("exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py"), 3)
        for action in ("manual-capabilities", "manual-sleep", "automatic-capabilities",
                       "automatic-sleep", "guided-sleep", "restart"):
            result = subprocess.run(
                ["/bin/bash", "-c", template], text=True, capture_output=True,
                env={**os.environ, "SSH_ORIGINAL_COMMAND": "shed-" + action},
            )
            if action.startswith("manual-"):
                self.assertEqual((result.returncode, result.stdout.strip()), (0, action))
            else:
                self.assertEqual((result.returncode, result.stdout), (126, ""))


if __name__ == "__main__":
    unittest.main()
