"""Endpoint addresses for the HA bridge and this host's primary private LAN."""

from dataclasses import dataclass, replace
import fcntl
import ipaddress
from pathlib import Path
import re
import socket
import struct

from settings import HA_INTERNAL, LAN

MCP_PORT = 18796
MCP_PATH = "/mcp"
MCP_TRANSPORT = "streamable-http"
LEGACY_BRIDGE = "172.30.32.1"


def lan_interface():
    """Read the kernel's lowest-metric IPv4 default route and interface address."""
    routes = Path("/proc/net/route").read_text().splitlines()[1:]
    defaults = [f for line in routes if len(f := line.split()) >= 8
                and f[1] == "00000000" and f[7] == "00000000" and int(f[3], 16) & 1]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for route in sorted(defaults, key=lambda row: int(row[6])):
            name = route[0].encode("ascii")
            if len(name) > 15:
                continue
            request = struct.pack("256s", name)
            try:
                address = socket.inet_ntoa(fcntl.ioctl(sock, 0x8915, request)[20:24])
                mask = socket.inet_ntoa(fcntl.ioctl(sock, 0x891B, request)[20:24])
                interface = ipaddress.IPv4Interface(f"{address}/{mask}")
            except (OSError, ValueError):
                continue
            if interface.ip not in HA_INTERNAL and any(interface.ip in net for net in LAN):
                return interface
    return None


@dataclass(frozen=True)
class EndpointAddresses:
    hostname: str | None = None
    bridge: str = LEGACY_BRIDGE
    lan: ipaddress.IPv4Interface | None = None
    lan_active: bool = False

    @classmethod
    def from_supervisor(cls, info, *, enable_lan=False):
        hostname = info.get("hostname")
        if not isinstance(hostname, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", hostname):
            hostname = None
        try:
            ip = ipaddress.IPv4Address(info.get("ip_address"))
            bridge = str(ip) if ip in HA_INTERNAL else LEGACY_BRIDGE
        except ValueError:
            bridge = LEGACY_BRIDGE
        try:
            lan = lan_interface()
        except (OSError, ValueError):
            lan = None
        return cls(hostname, bridge, lan, enable_lan and lan is not None)

    @property
    def internal_url(self):
        return f"http://{self.hostname or self.bridge}:{MCP_PORT}{MCP_PATH}"

    @property
    def lan_url(self):
        return f"http://{self.lan.ip}:{MCP_PORT}{MCP_PATH}" if self.lan is not None else None

    @property
    def allowed_hosts(self):
        hosts = {LEGACY_BRIDGE, self.bridge}
        if self.hostname:
            hosts.update({self.hostname, f"{self.hostname}.local.hass.io"})
        if self.lan_active:
            hosts.add(str(self.lan.ip))
        return sorted(f"{host}:{MCP_PORT}" for host in hosts)

    def reserve_lan(self):
        """Reserve the advertised interface before showing it as active."""
        if not self.lan_active:
            return self, None
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((str(self.lan.ip), MCP_PORT))
            sock.listen()
        except OSError:
            sock.close()
            return replace(self, lan_active=False), None
        return self, sock
