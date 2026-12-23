import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("authorize_lab_key", Path(__file__).resolve().parents[1] / "receivers/shed_lab/authorize-lab-key.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)
RAW = b"public SSH key fixture"
FINGERPRINT = "SHA256:" + base64.b64encode(hashlib.sha256(RAW).digest()).decode().rstrip("=")
LINE = b'from="192.168.0.4",restrict,expiry-time="20261224051148Z",' + module.OLD + b" ssh-ed25519 " + base64.b64encode(RAW) + b" pi4-lab\n"
OTHER = b'from="192.168.0.3",restrict,command="/bin/false" ssh-ed25519 b3RoZXI= production\n'


def test_authorizes_just_the_selected_existing_key():
    original = OTHER + LINE
    expected = OTHER + LINE.replace(module.OLD, module.NEW)
    assert module.enroll(original, FINGERPRINT, NOW) == expected
    assert module.enroll(expected, FINGERPRINT, NOW) == expected


def test_leaves_later_duplicate_rules_intact():
    first = LINE.replace(b'from="192.168.0.4",restrict', b'restrict,from="192.168.0.4"')
    duplicate = LINE.replace(b"pi4-lab", b"later-copy")
    assert module.enroll(first + duplicate, FINGERPRINT, NOW) == first.replace(module.OLD, module.NEW) + duplicate


@pytest.mark.parametrize("original", [
    LINE.replace(b"192.168.0.4", b"192.168.0.3") + LINE,
    LINE.replace(b"192.168.0.4", b"192.168.0.3"),
    LINE.replace(b"20261224051148Z", b"20261222051148Z"),
    LINE.replace(b",restrict", b""),
    OTHER,
])
def test_refuses_ambiguous_expired_or_non_lab_key(original):
    with pytest.raises(ValueError):
        module.enroll(original, FINGERPRINT, NOW)
