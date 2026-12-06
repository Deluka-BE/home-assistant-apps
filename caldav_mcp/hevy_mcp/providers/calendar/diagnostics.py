"""Bounded timezone-only failure diagnostics; never dump ICS or event text."""
from datetime import date, datetime
import hashlib
import json
import logging
import re

LOG = logging.getLogger("hevy_mcp.calendar.timezone")


def fingerprint(value):
    return hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()


def safe_text(value, secrets=(), identifier=False):
    text = str(value)
    if any(secret and secret in text for secret in secrets):
        return "[redacted]"
    if (len(text) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in text)
            or re.search(r"[a-z]{4}(?:-[a-z]{4}){3}", text)
            or "://" in text or "@" in text):
        return "[redacted]"
    if identifier and not re.fullmatch(r"[A-Za-z0-9_+./ -]+", text):
        return "[redacted]"
    return text


def date_value(prop):
    if prop is None or isinstance(prop, list):
        return None
    encoded = prop.to_ical()
    # Only exact lexical date forms are allowed. Never include arbitrary values.
    return encoded.decode("ascii") if re.fullmatch(rb"\d{8}(?:T\d{6}Z?)?", encoded) else "[invalid/redacted]"


def received_values(payload):
    """Read only whitelisted lexical dates from unfolded VEVENT properties."""
    text = payload.decode('utf-8', errors='replace') if isinstance(payload, bytes) else payload
    text = re.sub(r'\r?\n[ \t]', '', text)
    result, current, depth = [], None, 0
    for line in text.splitlines():
        if line == 'BEGIN:VEVENT':
            current, depth = {}, 1
            result.append(current)
        elif current is not None:
            if line.startswith('BEGIN:'):
                depth += 1
            elif line.startswith('END:'):
                depth -= 1
                if depth == 0:
                    current = None
            elif depth == 1:
                match = re.fullmatch(r'(DTSTART|DTEND|RECURRENCE-ID)(?:;[^:]*)?:(\d{8}(?:T\d{6}Z?)?)', line)
                if match:
                    current[match[1]] = match[2]
    return result


def property_summary(component, name, vtimezones, secrets=(), raw_values=None):
    prop = component.get(name)
    if prop is None:
        return {"present": False}
    if isinstance(prop, list):
        return {"present": True, "duplicate": True}
    params = getattr(prop, "params", {})
    safe_params = {}
    for key in ("VALUE", "TZID", "RANGE"):
        if key in params:
            safe_params[key] = safe_text(params[key], secrets, identifier=True)
    value = getattr(prop, "dt", None)
    aware = isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None
    tzid = params.get("TZID")
    return {"present": True, "value": (raw_values or {}).get(name, date_value(prop)),
            "value_source": 'received' if name in (raw_values or {}) else 'reserialized', "parameters": safe_params,
            "other_parameter_count": len(set(params) - {"VALUE", "TZID", "RANGE"}),
            "decoded_kind": "datetime" if isinstance(value, datetime) else "date" if isinstance(value, date) else "invalid",
            "aware": aware, "matching_vtimezone": tzid is not None and str(tzid) in vtimezones}


def observance_summary(component):
    result = {"dtstart": date_value(component.get("DTSTART"))}
    for name in ("TZOFFSETFROM", "TZOFFSETTO"):
        prop = component.get(name)
        encoded = prop.to_ical() if prop is not None else b""
        if isinstance(encoded, str):
            encoded = encoded.encode('ascii', errors='replace')
        result[name.lower()] = encoded.decode("ascii") if re.fullmatch(rb"[+-]\d{4}(?:\d{2})?", encoded) else None
    rule = component.get("RRULE")
    if rule is not None:
        allowed = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYHOUR", "BYMINUTE", "BYSECOND", "BYSETPOS", "WKST"}
        encoded = rule.to_ical()
        valid = len(encoded) <= 512 and re.fullmatch(rb"[A-Z0-9=,;+-]+", encoded)
        result["rrule"] = encoded.decode("ascii") if valid and set(rule) <= allowed else "[invalid/redacted]"
    for name in ('RDATE', 'EXDATE'):
        props = component.get(name)
        if props is not None:
            props = props if isinstance(props, list) else [props]
            values = []
            for prop in props[:4]:
                encoded = prop.to_ical()
                encoded = encoded.encode('ascii', errors='replace') if isinstance(encoded, str) else encoded
                parts = encoded.split(b',')
                values.extend(p.decode('ascii') for p in parts[:8] if re.fullmatch(rb'\d{8}(?:T\d{6}Z?)?', p))
            result[name.lower()] = values[:8]
            result[name.lower() + '_truncated'] = len(props) > 4 or len(values) > 8
    return result


def emit(component, calendar, calendar_id=None, calendar_name=None, stage="wire", secrets=(), raw_values=None):
    zones = calendar.walk("VTIMEZONE")
    ids = {str(z.get("TZID")) for z in zones if z.get("TZID") is not None}
    report = {
        "stage": stage if stage in ("wire", "expanded") else "unknown",
        "calendar_id": calendar_id if isinstance(calendar_id, str) and re.fullmatch(r"[a-f0-9]{64}", calendar_id) else "unavailable",
        "calendar_name": safe_text(calendar_name, secrets) if calendar_name is not None else "unavailable",
        "uid_sha256": fingerprint(component.get("UID", "")),
        "vtimezone_count": len(zones),
        "vtimezone_definitions": [{"tzid": safe_text(z.get("TZID", ""), secrets, identifier=True),
                                   "standard": [observance_summary(o) for o in z.walk("STANDARD")[:4]],
                                   "daylight": [observance_summary(o) for o in z.walk("DAYLIGHT")[:4]],
                                   "observances_truncated": len(z.walk("STANDARD")) > 4 or len(z.walk("DAYLIGHT")) > 4} for z in zones[:8]],
        "vtimezone_list_truncated": len(zones) > 8,
        "x_wr_timezone": safe_text(calendar.get("X-WR-TIMEZONE"), secrets, identifier=True) if calendar.get("X-WR-TIMEZONE") is not None else None,
        "dtstart": property_summary(component, "DTSTART", ids, secrets, raw_values),
        "dtend": property_summary(component, "DTEND", ids, secrets, raw_values),
        "recurrence_id": property_summary(component, "RECURRENCE-ID", ids, secrets, raw_values),
    }
    LOG.warning("CalDAV timezone diagnostic: %s", json.dumps(report, sort_keys=True))
    return report
