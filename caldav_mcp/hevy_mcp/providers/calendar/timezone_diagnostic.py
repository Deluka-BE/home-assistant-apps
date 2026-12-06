"""Temporary, bounded collection-timezone inspection; no event interpretation."""
from icalendar import Calendar
from .models import TimezoneDiagnostic, TimezoneObservance
from .diagnostics import safe_text, observance_summary


def inspect_timezone(payload, secrets=()):
    if payload is None:
        return TimezoneDiagnostic(present=False, parse_status="absent", validation_status="not_checked")
    invalid = TimezoneDiagnostic(present=True, parse_status="invalid", validation_status="not_checked")
    if not isinstance(payload, (str, bytes)) or len(payload) > 65536 or not payload:
        return invalid
    try:
        calendar = Calendar.from_ical(payload)
        zones = calendar.subcomponents
        if calendar.name != "VCALENDAR" or len(zones) != 1 or zones[0].name != "VTIMEZONE":
            return TimezoneDiagnostic(present=True, parse_status="parsed", validation_status="invalid_structure")
        zone = zones[0]
        tzid = zone.get("TZID")
        if tzid is None or isinstance(tzid, list) or not str(tzid):
            return TimezoneDiagnostic(present=True, parse_status="parsed", validation_status="invalid_definition")
        observations = zone.subcomponents
        if not observations or any(o.name not in {"STANDARD", "DAYLIGHT"} for o in observations):
            return TimezoneDiagnostic(present=True, parse_status="parsed", validation_status="invalid_definition")
        valid = True
        for o in observations:
            summary = observance_summary(o)
            valid = valid and all(summary.get(k) not in (None, "[invalid/redacted]") for k in ("dtstart", "tzoffsetfrom", "tzoffsetto"))
        # Validate the supplied definition, never substitute a system TZID lookup.
        if valid:
            zone.to_tz(lookup_tzid=False)
        def summaries(name):
            result = []
            for o in [o for o in observations if o.name == name][:4]:
                approved = {k: v for k, v in observance_summary(o).items()
                            if k in TimezoneObservance.model_fields}
                result.append(TimezoneObservance(**approved))
            return result
        return TimezoneDiagnostic(present=True, parse_status="parsed",
            validation_status="valid_definition" if valid else "invalid_definition",
            tzid=safe_text(tzid, secrets, identifier=True), standard=summaries("STANDARD"),
            daylight=summaries("DAYLIGHT"),
            observances_truncated=any(sum(o.name == name for o in observations) > 4 for name in ("STANDARD", "DAYLIGHT")))
    except Exception:
        # Never echo parser exceptions or upstream content.
        return invalid
