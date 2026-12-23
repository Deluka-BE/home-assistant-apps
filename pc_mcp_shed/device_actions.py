"""Names shared by the register, user interface and fixed SSH protocol."""

from typing import Literal

PowerAction = Literal["sleep", "hibernate", "restart", "pause", "resume"]
DevicePowerAction = Literal["sleep", "hibernate", "restart", "pause", "resume", "start", "shutdown"]
HOST_ACTIONS = {"sleep": "Slaapstand", "hibernate": "Sluimerstand", "restart": "Herstarten"}
VM_ACTIONS = {"pause": "Pauzeren", "resume": "Hervatten"}
DEVICE_ACTIONS = HOST_ACTIONS | VM_ACTIONS
VM_COMMANDS = {"capabilities": "vm-capabilities", "pause": "vm-pause", "resume": "vm-resume"}


def action_family(kind, route):
    if kind in ("windows", "linux") and route == "openssh":
        return HOST_ACTIONS.keys()
    if kind == "vm" and route == "shed":
        return VM_ACTIONS.keys()
    return frozenset()
