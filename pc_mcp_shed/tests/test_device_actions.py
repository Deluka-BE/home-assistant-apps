"""Also runs with stdlib unittest inside a no-network Pi 4 test container."""

import asyncio
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import admin_ui
import smoke
from devices import Registry
from receivers import pc_mcp_receiver as receiver
import windows_transport as transport


KEY = "ssh-ed25519 " + base64.b64encode(
    b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"x" * 32,
).decode("ascii")


def device(kind, *, power=(), old_shutdown=False):
    return {
        "id": "desktop" if kind == "windows" else kind,
        "label": kind.capitalize(), "kind": kind, "connection": "shed" if kind == "vm" else "openssh",
        "ipv4": {"windows": "192.168.10.8", "linux": "192.168.10.9", "vm": ""}[kind],
        "user": "" if kind == "vm" else "pc_mcp",
        "host_key": "" if kind == "vm" else KEY,
        "allow_shutdown": old_shutdown,
        **({"power_actions": list(power)} if power else {}),
    }


class RegisterTests(unittest.TestCase):
    def test_existing_registry_and_new_devices(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "devices.json"
            old = device("windows", old_shutdown=True)
            reg = Registry(p)
            reg.save(old, create=True)
            snapshot = p.read_bytes()
            self.assertEqual(reg.device("desktop"), old)
            self.assertEqual(p.read_bytes(), snapshot)
            with self.assertRaises(ValueError):
                reg.save(device("linux", power=["sleep"]), create=True)
            reg.save(device("linux"), create=True)
            self.assertEqual(reg.device("linux").get("power_actions", []), [])
            self.assertIsNone(reg.windows("linux"))
            reg.save(device("linux", power=["sleep"]), create=False)
            with self.assertRaises(ValueError):
                reg.save(device("linux", power=["pause"]), create=False)
            changed = {**reg.device("linux"), "ipv4": "192.168.10.30"}
            reg.save(changed, create=False)
            self.assertEqual(reg.device("linux").get("power_actions", []), [])


class ReceiverTests(unittest.TestCase):
    def test_linux_capabilities_and_literal_commands(self):
        args = SimpleNamespace(kind="linux", device_id="linux", allow=["sleep", "hibernate"], legacy_shed=None)
        calls, replies = [], []

        def fake(argv):
            calls.append(argv)
            if "CanSuspend" in argv:
                return subprocess.CompletedProcess(argv, 0, b's "yes"\n', b"")
            if "CanHibernate" in argv:
                return subprocess.CompletedProcess(argv, 0, b's "challenge"\n', b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        self.assertEqual(receiver.dispatch(args, "capabilities", fake, replies.append), 0)
        self.assertEqual(json.loads(replies[-1])["actions"], ["sleep"])
        self.assertTrue(all(call[-1].startswith("Can") for call in calls))
        calls.clear()
        self.assertEqual(receiver.dispatch(args, "sleep; shutdown", fake, replies.append), 64)
        self.assertEqual(calls, [])
        self.assertEqual(receiver.dispatch(args, "hibernate", fake, replies.append), 65)
        self.assertFalse(any("Hibernate" in call for call in calls))
        self.assertEqual(receiver.dispatch(args, "sleep", fake, replies.append), 0)
        self.assertEqual(calls[-1][-3:], ("Suspend", "b", "false"))

    def test_vm_receiver_uses_a_locally_configured_vmx(self):
        args = SimpleNamespace(kind="vm", allow=["pause", "resume"],
                               vmx="/fixed/lab path/test.vmx", legacy_shed=None)
        calls, replies = [], []

        def fake(argv):
            calls.append(argv)
            out = b"pause Path to vmx file\nunpause Path to vmx file\n" if len(argv) == 1 else b""
            return subprocess.CompletedProcess(argv, 0, out, b"")

        self.assertEqual(receiver.dispatch(args, "vm-capabilities", fake, replies.append), 0)
        self.assertEqual(json.loads(replies[-1])["actions"], ["pause", "resume"])
        self.assertEqual(receiver.dispatch(args, "vm-pause evil.vmx", fake, replies.append), 64)
        self.assertEqual(receiver.dispatch(args, "vm-pause", fake, replies.append), 0)
        self.assertEqual(calls[-1], (*receiver.VMRUN, "pause", args.vmx))
        self.assertEqual(receiver.dispatch(args, "vm-resume", fake, replies.append), 0)
        self.assertEqual(calls[-1], (*receiver.VMRUN, "unpause", args.vmx))


class ActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.reg = Registry(Path(self.temp.name) / "devices.json")
        self.production_actions = transport.released_manual_actions
        for module, name, value in (
            (transport, "REGISTRY", self.reg), (smoke, "REGISTRY", self.reg),
            (transport, "released_manual_actions", lambda d: transport.action_family(d["kind"], d["connection"])),
            (transport, "LOCK", asyncio.Lock()), (transport, "_capabilities", {}),
            (transport.shed, "lock", asyncio.Lock()), (transport.shed, "legacy_ready", True),
            (transport.shed, "work_blockers", AsyncMock(return_value=[])),
            (transport, "ssh_target", lambda: "shed@192.168.10.55"),
        ):
            change = patch.object(module, name, value)
            change.start()
            self.addCleanup(change.stop)

    def enroll(self, kind, allowed=()):
        d = device(kind)
        self.reg.save(d, create=True)
        if allowed:
            self.reg.save({**d, "power_actions": list(allowed)}, create=False)
        return d["id"]

    async def test_unsaved_rights_do_not_contact_the_receiver(self):
        ident = self.enroll("windows", ("sleep",))
        linux = self.enroll("linux")
        vm = self.enroll("vm")
        with patch.object(transport, "released_manual_actions", self.production_actions), \
                patch.object(transport, "_managed_exchange") as exchange:
            for device_id, action in ((ident, "restart"), (ident, "hibernate"), (linux, "sleep"), (vm, "pause")):
                self.assertEqual((await transport.request_device_power(device_id, action)).outcome, "action_disabled")
            exchange.assert_not_called()
            exchange.return_value = transport.WireCapabilities(frozenset({"sleep", "hibernate", "restart"}))
            self.assertEqual((await transport.pc_device_power(ident, "sleep", check_only=True)).outcome, "ready")
        self.assertEqual(self.reg.device(ident)["power_actions"], ["sleep"])

    async def test_desktop_mcp_sleep_matches_capabilities_and_obeys_saved_right(self):
        ident = self.enroll("windows", ("sleep",))
        with patch.object(transport, "released_manual_actions", self.production_actions), \
                patch.object(transport, "_managed_exchange") as exchange:
            exchange.side_effect = [
                transport.WireCapabilities(frozenset({"sleep", "restart"})),
                transport.WireCapabilities(frozenset({"sleep"})),
                transport.WireReply("unknown", "sleep_requested"),
            ]
            async with create_connected_server_and_client_session(transport.app) as session:
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                self.assertTrue(tools["pc_device_power"].annotations.destructiveHint)
                self.assertFalse(tools["pc_device_power"].annotations.idempotentHint)
                args = {"device_id": ident, "action": "sleep"}
                cap = await session.call_tool("pc_device_power", {**args, "check_only": True})
                self.assertEqual(cap.structuredContent["outcome"], "ready")
                self.assertEqual([call.args[1] for call in exchange.await_args_list], ["capabilities"])
                reply = await session.call_tool("pc_device_power", args)
                self.assertEqual(reply.structuredContent["outcome"], "requested")
                self.assertEqual(reply.structuredContent["reason"], "sleep_requested")
                self.reg.save({**self.reg.device(ident), "power_actions": []}, create=False)
                denied = await session.call_tool("pc_device_power", args)
                self.assertEqual(denied.structuredContent["outcome"], "refused")
                self.assertEqual(denied.structuredContent["reason"], "action_disabled")
            self.assertEqual([call.args[1] for call in exchange.await_args_list],
                             ["capabilities", "capabilities", "sleep"])

    async def test_host_actions_require_both_permissions_and_receiver_confirmation(self):
        pc = self.enroll("windows", ("sleep", "hibernate", "restart"))
        linux = self.enroll("linux", ("restart",))
        seen = []

        async def mock(obj, action):
            seen.append((obj["kind"], action))
            if action == "capabilities":
                return transport.WireCapabilities(frozenset({"sleep", "restart"}))
            return transport.WireReply("unknown", f"{action}_requested")

        with patch.object(transport, "invoke_windows", mock):
            self.assertEqual((await transport.request_device_power(linux, "sleep")).outcome, "action_disabled")
            self.assertEqual((await transport.request_device_power(linux, "pause")).outcome, "action_not_supported")
            self.assertEqual(seen, [])
            self.assertEqual((await transport.request_device_power(pc, "hibernate")).outcome, "action_not_verified")
            self.assertEqual(seen, [("windows", "capabilities")])
            self.assertEqual((await transport.request_device_power(pc, "sleep")).outcome, "sleep_requested")
            self.assertEqual((await transport.request_device_power(linux, "restart")).outcome, "restart_requested")
            self.assertEqual(seen[-4:], [("windows", "capabilities"), ("windows", "sleep"),
                                        ("linux", "capabilities"), ("linux", "restart")])

    async def test_permission_change_during_probe_stops_dispatch(self):
        ident = self.enroll("linux", ("restart",))

        async def revoke(obj, action):
            self.assertEqual(action, "capabilities")
            self.reg.save({**obj, "power_actions": []}, create=False)
            return transport.WireCapabilities(frozenset({"restart"}))

        with patch.object(transport, "invoke_windows", revoke):
            reply = await transport.request_device_power(ident, "restart")
        self.assertEqual(reply.outcome, "blocked_device_changed")

    async def test_legacy_shed_refusal_hides_vm_actions_then_only_the_vm_route_is_used(self):
        ident = self.enroll("vm", ("pause", "resume"))
        commands = []
        advertised = False

        async def mock(command, *, expected_target):
            self.assertEqual(expected_target, "shed@192.168.10.55")
            commands.append(command)
            if command == "vm-capabilities":
                if advertised:
                    return 0, b'{"device_id":"shed-vm","protocol":1,"actions":["pause","resume"]}'
                return 64, b""
            action = command.removeprefix("vm-")
            return 0, json.dumps({"device_id": "shed-vm", "host": "unknown",
                                  "outcome": f"{action}_requested"}).encode()

        with patch.object(transport.shed, "invoke", mock):
            self.assertEqual((await transport.request_device_power(ident, "pause")).outcome, "action_not_verified")
            self.assertEqual(commands, ["vm-capabilities"])
            self.assertEqual(transport.cached_actions(self.reg.device(ident)), set())
            advertised = True
            self.assertEqual((await transport.request_device_power(ident, "pause")).outcome, "pause_requested")
            self.assertEqual((await transport.request_device_power(ident, "resume")).outcome, "resume_requested")
            self.assertEqual(commands[1:], ["vm-capabilities", "vm-pause", "vm-capabilities", "vm-resume"])

    async def test_no_retry_after_transport_loses_acknowledgement(self):
        ident = self.enroll("windows", ("restart",))
        calls = []

        async def mock(obj, action):
            calls.append(action)
            if action == "capabilities":
                return transport.WireCapabilities(frozenset({"restart"}))
            return transport.WireFailure("ssh_timeout")

        with patch.object(transport, "invoke_windows", mock):
            reply = await transport.request_device_power(ident, "restart")
        self.assertEqual(reply.outcome, "uncertain_do_not_retry")
        self.assertEqual(calls, ["capabilities", "restart"])

    async def test_ingress_shows_and_grants_only_positively_advertised_actions(self):
        ident = self.enroll("linux")
        seen = []

        async def mock(obj, action):
            seen.append(action)
            self.assertEqual(action, "capabilities")
            return transport.WireCapabilities(frozenset({"sleep", "restart"}))

        with patch.object(transport, "invoke_windows", mock):
            app = smoke.admin_app("public test identity")
            proxy = httpx.ASGITransport(app=app, client=(admin_ui.SUPERVISOR_IP, 55000))
            header = {"x-remote-user-id": "admin-fixture"}
            async with httpx.AsyncClient(transport=proxy, base_url="http://ha.test", headers=header) as client:
                front = (await client.get("/")).text
                self.assertNotIn("./sleep", front)
                edit = (await client.get("/", params={"edit": ident})).text
                self.assertIn("Slaapstand toestaan", edit)
                self.assertIn("Herstarten toestaan", edit)
                self.assertNotIn("Sluimerstand toestaan", edit)
                csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', edit)[1]
                old = self.reg.device(ident)
                fields = {**{k: old[k] for k in ("id", "label", "kind", "connection", "ipv4", "user", "host_key")},
                          "mode": "edit", "csrf": csrf, "power_fields": "sleep,restart"}
                denied = await client.post("/", data={**fields, "allow_hibernate": "yes"})
                self.assertEqual(denied.status_code, 400)
                saved = await client.post("/", data={**fields, "allow_sleep": "yes"})
                self.assertEqual(saved.status_code, 303)
                self.assertEqual(self.reg.device(ident)["power_actions"], ["sleep"])
                front = (await client.get("/")).text
                self.assertIn('action="./sleep"', front)
                self.assertNotIn('action="./restart"', front)
        self.assertEqual(seen, ["capabilities", "capabilities"])

    async def test_strict_wire_validation(self):
        for body in (
            {"device_id": "wrong", "protocol": 1, "actions": ["sleep"]},
            {"device_id": "desktop", "protocol": True, "actions": ["sleep"]},
            {"device_id": "desktop", "protocol": 1, "actions": ["sleep", "sleep"]},
            {"device_id": "desktop", "protocol": 1, "actions": ["poweroff"]},
            {"device_id": "desktop", "protocol": 1, "actions": [["sleep"]]},
        ):
            reply = transport._classify("capabilities", 0, json.dumps(body).encode(), b"")
            self.assertEqual(reply, transport.WireFailure("response_invalid"))
        self.assertEqual(transport._classify(
            "capabilities", 0, b'{"device_id":"desktop","protocol":1,"actions":["sleep"]}', b"",
        ), transport.WireCapabilities(frozenset({"sleep"})))
        self.assertEqual(transport._classify(
            "restart", 0, b'{"device_id":"desktop","host":"unknown","outcome":"shutdown_requested"}', b"",
        ), transport.WireFailure("response_invalid"))


if __name__ == "__main__":
    unittest.main()
