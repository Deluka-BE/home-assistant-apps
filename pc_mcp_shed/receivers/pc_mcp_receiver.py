#!/usr/bin/env python3
"""Forced SSH command for a systemd Linux PC or a single VMware Workstation VM."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

LOGIN = ("/usr/bin/busctl", "--system", "--allow-interactive-authorization=no", "call",
         "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager")
VMRUN = ("/usr/bin/vmrun", "-T", "ws")
LINUX = {"sleep": "Suspend", "hibernate": "Hibernate", "restart": "Reboot"}
VM = {"pause": "pause", "resume": "unpause"}
LEGACY = ("status", "poweroff-check", "poweroff")


def run(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=7, check=False)


def available(args, run_cmd):
    if args.kind == "linux":
        actions = set()
        for action in args.allow:
            result = run_cmd((*LOGIN, "Can" + LINUX[action]))
            if result.returncode == 0 and result.stdout.strip() == b's "yes"':
                actions.add(action)
        return actions
    if not args.allow:
        return set()
    # List is read-only. Check the installed vmrun verbs without issuing either command.
    help_result = run_cmd((VMRUN[0],))
    help_text = help_result.stdout + b"\n" + help_result.stderr
    running = run_cmd((*VMRUN, "list"))
    if running.returncode != 0:
        return set()
    return {action for action in args.allow
            if re.search(rb"(?m)^\s*" + VM[action].encode("ascii") + rb"[ \t]+", help_text)}


def dispatch(args, command, run_cmd=run, output=print):
    if args.kind == "vm" and args.legacy_shed and command in LEGACY:
        # Keep the effective legacy SSH receiver and output contract for these three literals.
        os.execv(args.legacy_shed, [args.legacy_shed])
    table = LINUX if args.kind == "linux" else VM
    prefix = "vm-" if args.kind == "vm" else ""
    wire_id = "shed-vm" if args.kind == "vm" else args.device_id
    if command == "status" and args.kind == "linux":
        output(json.dumps({"device_id": wire_id, "host": "online", "outcome": "checked"}))
        return 0
    known = {prefix + action: action for action in table}
    if command != prefix + "capabilities" and command not in known:
        return 64
    try:
        supported = available(args, run_cmd)
        if command == prefix + "capabilities":
            output(json.dumps({"device_id": wire_id, "protocol": 1, "actions": sorted(supported)}))
            return 0
        action = known[command]
        if action not in supported:
            return 65
        if args.kind == "linux":
            argv = (*LOGIN, table[action], "b", "false")
        else:
            argv = (*VMRUN, table[action], args.vmx)
        result = run_cmd(argv)
        if result.returncode == 0:
            output(json.dumps({"device_id": wire_id, "host": "unknown", "outcome": f"{action}_requested"}))
            return 0
    except (OSError, subprocess.SubprocessError):
        pass
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=("linux", "vm"), required=True)
    parser.add_argument("--device-id")
    parser.add_argument("--vmx")
    parser.add_argument("--legacy-shed")
    parser.add_argument("--allow", action="append", default=[])
    args = parser.parse_args()
    if args.kind == "linux":
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", args.device_id or "") or args.device_id == "shed":
            return 64
        if set(args.allow) - LINUX.keys() or args.vmx or args.legacy_shed:
            return 64
    else:
        if set(args.allow) - VM.keys() or args.device_id or not args.vmx:
            return 64
        try:
            vmx = Path(args.vmx)
            if not vmx.is_absolute() or vmx.suffix != ".vmx" or not vmx.is_file():
                return 64
            args.vmx = str(vmx.resolve(strict=True))
            if args.legacy_shed and (not Path(args.legacy_shed).is_absolute()
                                     or Path(args.legacy_shed).resolve() == Path(__file__).resolve()):
                return 64
        except OSError:
            return 64
    return dispatch(args, os.environ.get("SSH_ORIGINAL_COMMAND", ""))


if __name__ == "__main__":
    sys.exit(main())
