"""Fail-closed single-occurrence deletion, preserving all other wire bytes.

No resource serialization: unknown properties/components and folding survive.
The parser is used for validation and recurrence membership only.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from icalendar import Calendar, Event, vDDDTypes
from recurring_ical_events import CalendarQuery

from .config import CalendarError
from .event_ids import occurrence
from .provider import time_kind


def reject():
    raise CalendarError("Cannot prove safe single-occurrence deletion; list events again or use a standalone event.")


def wire_events(raw):
    """Locate direct VEVENT spans without reformatting even a single property."""
    if not isinstance(raw, bytes) or not raw or len(raw) > 10 * 1024 * 1024:
        reject()
    newline = b'\r\n' if b'\r\n' in raw else b'\n'
    if not raw.endswith(newline) or b'\r' in raw.replace(newline, b'') or b'\n' in raw.replace(newline, b''):
        reject()
    lines = []
    offset = 0
    for line in raw.splitlines(keepends=True):
        body = line[:-len(newline)]
        if body.startswith((b' ', b'\t')):
            if not lines:
                reject()
            lines[-1][2] += body[1:]
            lines[-1][1] = offset + len(line)
        else:
            lines.append([offset, offset + len(line), body])
        offset += len(line)
    stack, spans, current = [], [], None
    for start, end, body in lines:
        upper = body.upper()
        if upper.startswith(b'BEGIN:'):
            name = upper[6:]
            if not stack and (name != b'VCALENDAR' or start != 0):
                reject()
            if name == b'VEVENT':
                if stack != [b'VCALENDAR']:
                    reject()
                current = [start, None, None]
            stack.append(name)
        elif upper.startswith(b'END:'):
            if not stack or stack.pop() != upper[4:]:
                reject()
            if upper == b'END:VEVENT':
                current[1:] = [end, start]
                spans.append(tuple(current))
                current = None
            if not stack and end != len(raw):
                reject()
        elif not stack or b':' not in body:
            reject()
    if stack:
        reject()
    return spans, newline, lines


def single(component, name, required=False):
    value = component.get(name)
    if isinstance(value, list) or (required and value is None):
        reject()
    return value


def domain(prop):
    kind = time_kind(prop)
    if set(prop.params) - {'VALUE', 'TZID'}:
        reject()
    if str(prop.params.get('VALUE', 'DATE' if kind == 'date' else 'DATE-TIME')).upper() != ('DATE' if kind == 'date' else 'DATE-TIME'):
        reject()
    tzid = prop.params.get('TZID')
    if tzid is not None and (kind != 'absolute' or isinstance(tzid, list)):
        reject()
    if tzid is not None and prop.to_ical().endswith(b'Z'):
        # TZID is forbidden on UTC values; a parser may silently ignore an
        # otherwise unresolved TZID when it sees the Z suffix.
        reject()
    return kind, str(tzid) if tzid is not None else None


def identity(prop):
    event = Event()
    event['RECURRENCE-ID'] = prop
    return occurrence(event)


def dates(component, name, expected_domain):
    props = component.get(name, [])
    result = []
    for prop in props if isinstance(props, list) else [props]:
        if set(prop.params) - {'VALUE', 'TZID'}:
            reject()
        for item in prop.dts:
            value = vDDDTypes(item.dt)
            value.params = deepcopy(prop.params)
            if domain(value) != expected_domain:
                reject()
            result.append(identity(value))
    return result


def payload_for_occurrence(raw, calendar, handle):
    spans, newline, lines = wire_events(raw)
    events = calendar.walk('VEVENT')
    if len(spans) != len(events) or any(c.errors for c in calendar.walk()):
        reject()
    zones = [str(single(c, 'TZID', True)) for c in calendar.walk('VTIMEZONE')]
    if len(zones) != len(set(zones)):
        reject()
    selected = [(i, c) for i, c in enumerate(events) if str(single(c, 'UID', True)) == handle['u']]
    masters = [(i, c) for i, c in selected if single(c, 'RECURRENCE-ID') is None]
    if len(masters) != 1:
        reject()
    master_index, master = masters[0]
    start = single(master, 'DTSTART', True)
    expected_domain = domain(start)
    if master.get('STATUS') == 'CANCELLED' or not any(master.get(n) is not None for n in ('RRULE', 'RDATE')):
        reject()
    rule = single(master, 'RRULE')
    if master.get('EXRULE') is not None:
        reject()
    if rule is not None:
        # Conservative first implementation: no sub-day rules, RSCALE, SKIP,
        # BYSETPOS, or opaque recurrence extensions. Never edit the rule itself.
        if set(rule) - {'FREQ', 'INTERVAL', 'COUNT', 'UNTIL', 'BYDAY', 'BYMONTHDAY', 'BYMONTH', 'WKST'}:
            reject()
        if str(rule.get('FREQ', [''])[0]) not in {'DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'}:
            reject()
        if 'COUNT' in rule and 'UNTIL' in rule:
            reject()
        if any(len(rule[k]) != 1 for k in ('FREQ', 'INTERVAL', 'COUNT', 'UNTIL', 'WKST') if k in rule):
            reject()
        if any(int(rule[k][0]) < 1 or int(rule[k][0]) > 100000 for k in ('INTERVAL', 'COUNT') if k in rule):
            reject()
        # Use original unfolded wire fields: parsers may collapse duplicates.
        begin, finish, _ = spans[master_index]
        rule_lines = [body for offset, _, body in lines
                      if begin < offset < finish and body.upper().startswith(b'RRULE')]
        if len(rule_lines) != 1 or not rule_lines[0].upper().startswith(b'RRULE:'):
            reject()
        fields = rule_lines[0].split(b':', 1)[1].upper().split(b';')
        names = [field.split(b'=')[0] for field in fields]
        if any(len(field.split(b'=')) != 2 for field in fields) or len(names) != len(set(names)):
            reject()
        if 'UNTIL' in rule:
            until = rule['UNTIL'][0]
            if expected_domain[0] == 'date':
                if isinstance(until, datetime) or not isinstance(until, date):
                    reject()
            elif not isinstance(until, datetime) or (until.tzinfo is None) != (expected_domain[0] == 'floating'):
                reject()
            elif expected_domain[0] == 'absolute' and until.utcoffset() != timedelta(0):
                reject()
    excluded = dates(master, 'EXDATE', expected_domain)
    dates(master, 'RDATE', expected_domain)
    overrides = []
    seen = []
    for index, component in selected:
        if index == master_index:
            continue
        rid = single(component, 'RECURRENCE-ID', True)
        if 'RANGE' in rid.params or domain(rid) != expected_domain:
            reject()
        key = identity(rid)
        if key in seen or any(component.get(n) is not None for n in ('RRULE', 'RDATE', 'EXRULE', 'EXDATE')):
            reject()
        seen.append(key)
        if key == handle['o']:
            if component.get('STATUS') == 'CANCELLED':
                reject()
            overrides.append((index, rid))
    wanted = handle['o']
    if wanted['kind'] != expected_domain[0]:
        reject()
    if wanted['kind'] == 'date':
        value = date.fromisoformat(wanted['value'])
        at = datetime.combine(value, datetime.min.time())
    else:
        value = datetime.fromisoformat(wanted['value'])
        if wanted['kind'] == 'absolute':
            value = value.astimezone(start.dt.tzinfo)
            # A single wall time at a fold/gap cannot be safely excluded alone.
            wall = value.replace(tzinfo=None)
            for fold in (0, 1):
                local = wall.replace(tzinfo=start.dt.tzinfo, fold=fold)
                back = local.astimezone(timezone.utc).astimezone(start.dt.tzinfo)
                if back.replace(tzinfo=None) != wall or local.utcoffset() != value.utcoffset():
                    reject()
        at = value
    rid = deepcopy(overrides[0][1]) if overrides else vDDDTypes(value)
    if not overrides:
        rid.params = deepcopy(start.params)
    if identity(rid) != wanted:
        reject()
    # Bound supported history. Recurrence engines may enumerate from DTSTART;
    # fail rather than accepting unbounded high-frequency work.
    start_day = start.dt.date() if isinstance(start.dt, datetime) else start.dt
    if abs((value.date() if isinstance(value, datetime) else value) - start_day) > timedelta(days=36600):
        reject()
    if wanted in excluded and not overrides:
        reject()
    candidate = deepcopy(master)
    if 'EXDATE' in candidate:
        del candidate['EXDATE']
    isolated = Calendar()
    isolated.add('VERSION', '2.0')
    for zone in calendar.walk('VTIMEZONE'):
        isolated.add_component(deepcopy(zone))
    isolated.add_component(candidate)
    # Exact original identity, independent of the moved DTSTART. Ignore existing
    # EXDATE only here: a detached override can legitimately coexist with one.
    matches = [c for c in CalendarQuery(isolated).between(at - timedelta(days=2), at + timedelta(days=2))
               if occurrence(c) == wanted]
    if len(matches) != 1 or domain(matches[0]['RECURRENCE-ID']) != expected_domain:
        reject()
    # Insert only a new content line and splice only the selected detached event.
    # All other bytes (including master DTSTART, RRULE, alarms, and zones) remain.
    edits = []
    if wanted not in excluded:
        header = b'EXDATE' + (b';' + rid.params.to_ical() if rid.params else b'')
        line = header + b':' + rid.to_ical()
        # RFC folding is byte-oriented; this line is ASCII except a TZID. Refuse
        # unusually long/non-ASCII TZIDs rather than splitting UTF-8 incorrectly.
        if len(line) > 75 or not line.isascii():
            reject()
        insert = spans[master_index][2]
        edits.append((insert, insert, line + newline))
    for index, _ in overrides:
        begin, end, _ = spans[index]
        edits.append((begin, end, b''))
    payload = raw
    for begin, end, replacement in sorted(edits, reverse=True):
        payload = payload[:begin] + replacement + payload[end:]
    # Confirm the surgical edits parse to precisely the intended semantic change.
    expected = deepcopy(calendar)
    expected_master = expected.walk('VEVENT')[master_index]
    if wanted not in excluded:
        expected_master.add('EXDATE', value, parameters=deepcopy(rid.params))
    for index, _ in overrides:
        expected.subcomponents.remove(expected.walk('VEVENT')[index])
    actual = Calendar.from_ical(payload)
    if actual.to_ical() != expected.to_ical() or any(c.errors for c in actual.walk()):
        reject()
    return payload
