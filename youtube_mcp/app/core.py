"""Shared error vocabulary, safe serialization and bounded input primitives."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

VERSION = "0.2.1"


def http_status(value):
    return value if type(value) is int and 100 <= value <= 599 else None


class Problem(Exception):
    def __init__(self, code, *, ambiguous=False, status=None):
        super().__init__(code)
        self.code = code
        self.ambiguous = ambiguous
        self.http_status = http_status(status)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def decode(blob):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("invalid number")

    return json.loads(blob, object_pairs_hook=unique, parse_constant=reject_constant)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise Problem("invalid_id")
    return value


def text(value, limit=200, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not value.strip() and not empty):
        raise Problem("invalid_text")
    return value.strip()


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Problem("invalid_integer")
    return value


def pacific_day(timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo("America/Los_Angeles")).date().isoformat()
