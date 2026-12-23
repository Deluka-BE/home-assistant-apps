import base64
import ipaddress
import json
import os
import re
import socket
import subprocess
from pathlib import Path

DATA = Path("/data")
LAN = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
HA_INTERNAL = ipaddress.IPv4Network("172.30.0.0/16")

def shed_ip(cfg=None):
    if cfg is None:
        cfg = shed_options()
    address = ipaddress.IPv4Address((cfg.get("shed_ipv4") or "").strip())
    if not any(address in net for net in LAN) or address in HA_INTERNAL:
        raise ValueError("Host must have a private LAN IPv4 address")
    return str(address)

def ssh_target(cfg=None):
    if cfg is None:
        cfg = shed_options()
    user = (cfg.get("shed_ssh_user") or "").strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise ValueError("Invalid SSH user")
    return f"{user}@{shed_ip(cfg)}"

def power_allowed(operation):
    from devices import POWER_OPTIONS, Registry

    try:
        legacy = options()
        registry = Registry(DATA / "pc-mcp" / "devices.json")
        if operation in POWER_OPTIONS and operation in legacy:
            return legacy[operation] is True and registry.shed_config().get(operation) is True
        internal = registry.app_settings()
        return internal is not None and internal["shed_power"].get(operation) is True
    except (OSError, ValueError):
        return False


def wol_mac():
    mac = (shed_options().get("wol_mac") or "").strip()
    if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", mac):
        raise ValueError("Invalid MAC address")
    raw = bytes.fromhex(mac.replace(":", ""))
    if not any(raw) or raw[0] & 1:
        raise ValueError("Expected a unicast MAC address")
    return raw

def options():
    return json.loads((DATA / "options.json").read_text())

def shed_options():
    # Keep HA options as a recovery path for the existing tools, not for new PCs.
    from devices import Registry
    path = DATA / "pc-mcp" / "devices.json"
    if path.exists():
        try:
            return Registry(path).shed_config() or options()
        except (OSError, ValueError):
            pass
    return options()


def wol_route():
    cfg = shed_options()
    target = shed_ip(cfg)
    value = (cfg.get("wol_source_ipv4") or "").strip()
    prefix = cfg.get("wol_lan_prefix", 24)
    if type(prefix) is not int or not 16 <= prefix <= 30:
        raise ValueError("Invalid LAN prefix")
    if not value:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((target, 9))  # routing lookup; no data is sent
            value = probe.getsockname()[0]
    address = ipaddress.IPv4Address(value)
    network = ipaddress.IPv4Network(f"{target}/{prefix}", strict=False)
    if address not in network or address in (network.network_address, network.broadcast_address) or str(address) == target or ipaddress.IPv4Address(target) in (network.network_address, network.broadcast_address):
        raise ValueError("Wake-on-LAN requires a Pi address on the same LAN as the Shed")
    return str(address), str(network.broadcast_address)

def host_pin(value, target):
    kind, blob = value.strip().split()
    if kind != "ssh-ed25519":
        raise ValueError("Expected the Shed's SSH Ed25519 host public key")
    data = base64.b64decode(blob, validate=True)
    if len(data) != 51 or not data.startswith(bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020")):
        raise ValueError("Invalid Ed25519 public key")
    return f"{target} {kind} {blob}\n"

def prepare_identity():
    private = DATA / "status_ed25519"
    if not private.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pc-mcp-shed", "-f", str(private)], check=True)
    public = subprocess.check_output(["ssh-keygen", "-y", "-f", str(private)], text=True).split()
    print("SHED_CLIENT_PUBLIC_KEY " + " ".join(public[:2]), flush=True)
    given = (shed_options().get("shed_host_key") or "").strip()
    if not given:
        print("SHED_HOST_KEY_REQUIRED: pin de publieke hostsleutel van de Shed.", flush=True)
        return False
    target = ssh_target().split("@", 1)[1]
    pin = host_pin(given, target)
    known = DATA / "known_hosts"
    if known.exists():
        if known.read_text() != pin:
            raise ValueError("Configured Shed host key differs from the saved pin")
    else:
        with os.fdopen(os.open(known, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(pin)
    return True
