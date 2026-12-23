"""Persist the minimum delay between manually waking Shed and automatic sleep."""

import math
import os
from pathlib import Path
import tempfile
import time

import settings


def _record() -> Path:
    return settings.DATA / "pc-mcp-shed-manual-wake"


def _duration():
    options = settings.options()
    if not isinstance(options, dict):
        raise ValueError("Invalid app options")
    minutes = options.get("shed_wake_hold_minutes", 30)
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise ValueError("Invalid Shed wake hold")
    return minutes * 60


def remember():
    path = _record()
    _duration()
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(str(time.time()))
            file.flush()
            os.fsync(file.fileno())
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def active():
    try:
        woke_at = float(_record().read_text())
    except FileNotFoundError:
        return False
    age = time.time() - woke_at
    if not math.isfinite(age) or age < 0:
        raise ValueError("Unverified Shed wake time")
    return age < _duration()
