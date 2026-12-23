#!/usr/bin/python3
"""Enroll one existing Pi 4 key without changing the remainder of its SSH options."""

import base64
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


OLD = b'command="/usr/local/libexec/pc-mcp-pi4-shed-route readonly"'
NEW = b'command="/usr/local/libexec/pc-mcp-pi4-shed-route readonly-sleep"'
KEY = re.compile(rb"^(?P<options>[^\r\n]+) ssh-ed25519 (?P<key>[A-Za-z0-9+/=]+)(?:[ \t]|\r?$)")


def enroll(original, fingerprint, now):
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        raise ValueError("Ongeldige publieke SSH-vingerafdruk.")
    lines = original.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = KEY.match(line)
        if match is None:
            continue
        raw = base64.b64decode(match["key"], validate=True)
        value = base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        if f"SHA256:{value}" == fingerprint:
            options = match["options"]
            break
    else:
        raise ValueError("De opgegeven sleutel is niet gevonden.")
    # sshd uses the first matching authorized line. Never extend a later duplicate.
    parts = options.split(b",")
    fixed = {b'from="192.168.0.4"', b"restrict"}
    expiry_values = [m[1] for part in parts if (m := re.fullmatch(rb'expiry-time="(\d{14}Z)"', part))]
    if len(parts) != 4 or not fixed.issubset(parts) or not ({OLD, NEW} & set(parts)) or len(expiry_values) != 1:
        raise ValueError("Deze regel is geen geldige, beperkte Pi 4-labsleutel.")
    expiry = datetime.strptime(expiry_values[0].decode(), "%Y%m%d%H%M%SZ").replace(tzinfo=timezone.utc)
    if expiry <= now:
        raise ValueError("De Pi 4-labsleutel is verlopen.")
    lines[index] = lines[index].replace(OLD, NEW, 1)
    return b"".join(lines)


def main(fingerprint):
    if os.getuid() == 0:
        raise ValueError("Draai dit alleen als eigenaar van de sleutelregels.")
    path = Path.home() / ".ssh/authorized_keys"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("Onverwachte eigenaar of toegang op authorized_keys.")
    original = path.read_bytes()
    updated = enroll(original, fingerprint, datetime.now(timezone.utc))
    if original == updated:
        print("De opgegeven Pi 4-sleutel was al geautoriseerd voor de slaaproute.")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="authorized_keys.before-pi4-sleep.", delete=False) as backup:
        backup.write(original)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".authorized_keys.", delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(updated)
            staged.flush()
            os.fsync(staged.fileno())
            if path.read_bytes() != original:
                raise ValueError("authorized_keys veranderde tijdens de update.")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Alleen de opgegeven Pi 4-sleutel kreeg toegang tot de slaaproute. Terugvalkopie: {backup.name}")


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("Geef exact één publieke SSH-vingerafdruk.")
        main(sys.argv[1])
    except (OSError, ValueError) as error:
        sys.exit(str(error))
