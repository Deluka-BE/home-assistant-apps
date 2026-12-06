"""Read-only discovery/normalization, with an isolated create-only transport scope."""
import base64
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import re
from caldav.elements import cdav
from recurring_ical_events import CalendarQuery

import caldav
from caldav.lib import error as daverror
from icalendar import Calendar as ICalendar
import niquests
from lxml import etree

from .config import CalendarError, Settings, safe_url
from .models import CalendarInfo, Calendars, CalendarEvent, Events
from .diagnostics import emit as emit_timezone_diagnostic
from .diagnostics import received_values

MAX_EVENTS = 2000


def access_error(status):
    if status == 401:
        return 'iCloud Calendar authentication failed (HTTP 401); configured credentials were not accepted.'
    return 'iCloud Calendar access denied (HTTP 403); authorization or DAV policy rejected the request.'


class ResourceGetError(CalendarError):
    """Bounded errors from a single, scoped resource GET; never upstream text."""
    def __init__(self, status):
        self.status = status
        if status in (404, 410):
            message = 'Calendar resource was not found; list events again.'
        elif status in (401, 403):
            message = access_error(status)
        elif status == 429:
            message = 'CalDAV resource GET rate limited; no automatic retry was performed.'
        elif 300 <= status < 400:
            message = 'CalDAV resource GET redirect rejected; no redirect was followed.'
        elif 500 <= status < 600:
            message = 'CalDAV resource GET server failure; no fallback was performed.'
        else:
            message = 'CalDAV resource GET returned an unexpected HTTP status.'
        super().__init__(message)


class DependencyLogFilter(logging.Filter):
    def filter(self, record):
        path = record.pathname.replace('\\', '/')
        return not any('/' + package + '/' in path for package in
                       ('caldav', 'icalendar', 'icalendar_searcher', 'niquests', 'urllib3', 'urllib3_future', 'recurring_ical_events'))


def validate_response(response, info=None, secrets=()):
    content = response.content
    if len(content) > 10 * 1024 * 1024:
        raise CalendarError("CalDAV response is too large; request a shorter range.")
    if not content:
        return
    content_type = response.headers.get('Content-Type', '').split(';')[0].lower()
    try:
        if content_type == 'text/calendar':
            payloads = [content]
        elif content_type in ('text/xml', 'application/xml', ''):
            if b'<!DOCTYPE' in content.upper() or b'<!ENTITY' in content.upper():
                raise ValueError()
            tree = etree.fromstring(content, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            payloads = [node.text for node in tree.iter('{urn:ietf:params:xml:ns:caldav}calendar-data') if node.text]
        else:
            raise ValueError()
        for payload in payloads:
            calendar = ICalendar.from_ical(payload)
            raw_dates = received_values(payload)
            for index, component in enumerate(calendar.walk('VEVENT')):
                # Validate before recurrence expansion can reinterpret floating times.
                checked_normalize(component, info or CalendarInfo(id='validation', name='validation'), calendar, 'wire', secrets,
                                  raw_dates[index] if index < len(raw_dates) else None)
    except CalendarError:
        raise
    except Exception:
        raise CalendarError("CalDAV returned an invalid XML or calendar response.") from None


def quiet_dependencies():
    # The library can log raw request/response bodies even at DEBUG.
    daverror.debug_dump_communication = False
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, DependencyLogFilter) for f in handler.filters):
            handler.addFilter(DependencyLogFilter())
    for name in list(logging.Logger.manager.loggerDict) + ["caldav", "niquests", "urllib3", "urllib3_future", "icalendar", "icalendar_searcher", "recurring_ical_events"]:
        if name.split('.')[0] in {"caldav", "niquests", "urllib3", "urllib3_future", "icalendar", "icalendar_searcher", "recurring_ical_events"}:
            logging.getLogger(name).disabled = True
    logging.getLogger('caldav').setLevel(logging.WARNING)


class ReadSession(niquests.Session):
    """Enforce read methods and HTTPS iCloud destinations, including redirects."""
    def request(self, method, url, **kwargs):
        quiet_dependencies()
        try:
            return self.read_request(method, url, **kwargs)
        except Exception:
            self.failed = True
            raise

    @contextmanager
    def resource_get_scope(self, target):
        if getattr(self, '_resource_get_target', None) is not None or not safe_url(target):
            raise CalendarError('Invalid resource GET scope.')
        self._resource_get_target = target
        try:
            yield
        finally:
            self._resource_get_target = None

    @contextmanager
    def create_scope(self, target, payload):
        if getattr(self, '_create_permission', None) is not None:
            raise CalendarError("Nested calendar create scopes are not allowed.")
        self._create_permission = (target, hashlib.sha256(payload).digest())
        try:
            yield
        finally:
            self._create_permission = None

    @contextmanager
    def mutation_scope(self, method, target, etag, payload=None):
        method = method.upper()
        if method not in {'PUT', 'DELETE'} or getattr(self, '_mutation_permission', None) is not None:
            raise CalendarError("Invalid or nested calendar mutation scope.")
        if not safe_url(target) or not isinstance(etag, str) or not etag:
            raise CalendarError("Calendar mutation requires a validated destination and ETag.")
        digest = hashlib.sha256(payload).digest() if payload is not None else None
        self._mutation_permission = (method, target, etag, digest)
        try:
            yield
        finally:
            self._mutation_permission = None

    def create_request(self, url, **kwargs):
        permission = getattr(self, '_create_permission', None)
        data = kwargs.get('data')
        headers = kwargs.get('headers', {})
        if (permission is None or str(url) != permission[0] or not safe_url(str(url))
                or not isinstance(data, bytes) or hashlib.sha256(data).digest() != permission[1]
                or headers.get('If-None-Match') != '*'
                or headers.get('Content-Type') != 'text/calendar; charset=utf-8'):
            raise CalendarError("CalDAV write rejected by create-only destination policy.")
        # Consume before transmission: library retries cannot send a second PUT.
        self._create_permission = None
        response = super().request('PUT', url, allow_redirects=False, **kwargs)
        if response.status_code not in (201, 412):
            response.close()
            raise CalendarError("CalDAV creation was not confirmed; no automatic retry or write redirect is allowed.")
        # Do not pass an arbitrary write-response body to DAVResponse's parser/logger.
        response._content = b''
        response.headers['Content-Length'] = '0'
        return response

    def mutation_request(self, method, url, **kwargs):
        permission = getattr(self, '_mutation_permission', None)
        if permission is None:
            raise CalendarError("CalDAV mutation rejected by destination policy.")
        expected_method, target, etag, digest = permission
        headers = kwargs.get('headers', {})
        data = kwargs.get('data')
        if (method.upper() != expected_method or str(url) != target or not safe_url(str(url))
                or headers.get('If-Match') != etag):
            raise CalendarError("CalDAV mutation rejected by destination policy.")
        if expected_method == 'PUT':
            if (not isinstance(data, bytes) or hashlib.sha256(data).digest() != digest
                    or headers.get('Content-Type') != 'text/calendar; charset=utf-8'):
                raise CalendarError("CalDAV update payload rejected by destination policy.")
        elif data not in (None, b''):
            raise CalendarError("CalDAV delete payload rejected by destination policy.")
        self._mutation_permission = None
        response = super().request(expected_method, target, allow_redirects=False, **kwargs)
        if response.status_code == 412:
            response.close()
            raise CalendarError("Calendar event changed since it was read; fetch it again before retrying.")
        if response.status_code in (404, 410):
            response.close()
            raise CalendarError("Calendar event was not found; list events again.")
        if response.status_code in (401, 403):
            response.close()
            raise CalendarError(access_error(response.status_code))
        if not 200 <= response.status_code < 300:
            response.close()
            raise CalendarError("CalDAV mutation was not confirmed; no automatic retry was performed.")
        response._content = b''
        response.headers['Content-Length'] = '0'
        return response

    def read_request(self, method, url, **kwargs):
        target = getattr(self, '_resource_get_target', None)
        if target is not None:
            if method.upper() != 'GET' or str(url) != target:
                raise CalendarError('Resource GET destination rejected.')
            # Consume before send: neither library retry nor another lookup may
            # issue a second request while this scope is active.
            self._resource_get_target = ''
            kwargs['allow_redirects'] = False
            response = super().request('GET', target, **kwargs)
            if response.status_code != 200:
                status = response.status_code
                try:
                    response.close()
                except Exception:
                    pass
                raise ResourceGetError(status) from None
            validate_response(response, getattr(self, 'diagnostic_calendar_info', None), getattr(self, 'diagnostic_secrets', ()))
            return response
        if method.upper() in {'PUT', 'DELETE'}:
            kwargs.pop('allow_redirects', None)
            if method.upper() == 'PUT' and getattr(self, '_create_permission', None) is not None:
                return self.create_request(url, **kwargs)
            return self.mutation_request(method, url, **kwargs)
        kwargs["allow_redirects"] = False
        for _ in range(6):
            if method.upper() not in {"GET", "OPTIONS", "PROPFIND", "REPORT"} or not safe_url(str(url)):
                raise CalendarError("CalDAV request rejected by read-only destination policy.")
            response = super().request(method, url, **kwargs)
            if response.status_code not in {301, 302, 307, 308}:
                if response.status_code >= 400:
                    if method.upper() == 'REPORT':
                        from .report_diagnostic import report_failure
                        try:
                            message = report_failure(response)
                        finally:
                            response.close()
                        raise CalendarError(message) from None
                    status = response.status_code
                    response.close()
                    if status in (401, 403):
                        raise CalendarError(access_error(status))
                    raise CalendarError("CalDAV server returned an unsuccessful HTTP response.")
                validate_response(response, getattr(self, 'diagnostic_calendar_info', None), getattr(self, 'diagnostic_secrets', ()))
                return response
            from urllib.parse import urljoin
            url = urljoin(str(url), response.headers.get("Location", ""))
            response.close()
        raise CalendarError("CalDAV discovery exceeded the redirect limit.")


def open_client(settings):
    quiet_dependencies()
    client = caldav.DAVClient(url=settings.url, username=settings.username,
                             password=settings.password.get_secret_value(), timeout=settings.timeout,
                             auth_type="basic", ssl_verify_cert=True, require_tls=True,
                             enable_rfc6764=False)
    # Explicit principal + calendar-home-set discovery; no DNS SRV/config-file discovery.
    client.session.close()
    client.session = ReadSession()
    client.session.diagnostic_secrets = (settings.username, settings.password.get_secret_value())
    client.session.trust_env = False  # No proxy/netrc or ambient credential discovery.
    return client


def instant(value: str) -> datetime:
    try:
        if not isinstance(value, str) or 'T' not in value:
            raise ValueError()
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise CalendarError("Datetime must be ISO 8601 with an explicit timezone offset.") from None


def token(parts):
    return base64.urlsafe_b64encode(json.dumps(parts, separators=(',', ':')).encode()).decode().rstrip('=')


def calendar_info(calendar):
    url = str(calendar.url)
    if not safe_url(url):
        raise CalendarError("Discovered calendar has an unsupported destination.")
    return CalendarInfo(id=hashlib.sha256(url.rstrip('/').encode()).hexdigest(),
                        name=str(calendar.name or "Unnamed calendar"))


def time_kind(prop):
    """Classify stored RFC 5545 values without assigning any timezone."""
    value = getattr(prop, 'dt', None)
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return 'absolute'
        if 'TZID' in getattr(prop, 'params', {}):
            raise CalendarError("CalDAV returned an explicit unresolved timezone; timing cannot be inferred safely.")
        if re.fullmatch(rb'\d{8}T\d{6}', prop.to_ical()):
            return 'floating'
        raise CalendarError("CalDAV returned an invalid datetime.")
    if isinstance(value, date):
        return 'date'
    raise CalendarError("CalDAV returned an invalid datetime.")


def normalize(component, info):
    if component.get('STATUS') == 'CANCELLED':
        return None
    uid = str(component.get('UID', ''))
    if not uid or component.get('DTSTART') is None:
        raise CalendarError("CalDAV returned an event without UID or start.")
    start = component.decoded('DTSTART')
    all_day = isinstance(start, date) and not isinstance(start, datetime)
    if not isinstance(start, date):
        raise CalendarError("CalDAV returned an invalid event start.")
    if component.get('DTEND') is not None:
        end = component.decoded('DTEND')
    elif component.get('DURATION') is not None:
        end = start + component.decoded('DURATION')
    else:
        end = start + timedelta(days=1) if all_day else start
    if not isinstance(end, date) or all_day != (not isinstance(end, datetime)):
        raise CalendarError("CalDAV event start/end types do not match.")
    kind = time_kind(component['DTSTART'])
    floating = kind == 'floating'
    if component.get('DTEND') is not None and time_kind(component['DTEND']) != kind:
        raise CalendarError("CalDAV event start/end time semantics do not match.")
    if not all_day and not floating:
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end < start:
        raise CalendarError("CalDAV returned an event ending before its start.")
    recurrence = component.get('RECURRENCE-ID')
    occurrence = None
    if recurrence is not None:
        value = component.decoded('RECURRENCE-ID')
        if time_kind(recurrence) != kind:
            raise CalendarError("CalDAV recurrence time semantics do not match its event.")
        if isinstance(value, datetime) and not floating:
            value = value.astimezone(timezone.utc)
        occurrence = value.isoformat()
    return CalendarEvent(event_id=token([info.id, uid, occurrence]), uid=uid,
                         title=str(component.get('SUMMARY', '')), start=start, end=end,
                         calendar=info, all_day=all_day, floating=floating,
                         location=str(component['LOCATION']) if 'LOCATION' in component else None,
                         description=str(component['DESCRIPTION']) if 'DESCRIPTION' in component else None)


def components(resource):
    # Parse through the actual iCalendar library, preserving VTIMEZONE/DST.
    return ICalendar.from_ical(resource.data).walk('VEVENT')


def checked_normalize(component, info, calendar, stage, secrets=(), raw_values=None):
    try:
        return normalize(component, info)
    except CalendarError as error:
        if str(error) == "CalDAV returned an explicit unresolved timezone; timing cannot be inferred safely.":
            try:
                emit_timezone_diagnostic(component, calendar, info.id, info.name, stage, secrets, raw_values)
            except Exception:
                # Diagnostics must never replace/relax the original security failure.
                pass
        raise


def normalized_events(resource, info, secrets=(), bounds=None, local_bounds=None):
    calendar = ICalendar.from_ical(resource.data)
    raw_dates = received_values(resource.data)
    groups = {}
    cancelled = {}
    for index, component in enumerate(calendar.walk('VEVENT')):
        # Validate original properties before any library expansion.
        row = checked_normalize(component, info, calendar, 'wire', secrets,
                                raw_dates[index] if index < len(raw_dates) else None)
        if row is None:
            cancelled.setdefault(str(component.get('UID', '')), []).append(component)
            continue
        kind = time_kind(component['DTSTART'])
        for name in ('RDATE', 'EXDATE'):
            props = component.get(name, [])
            for prop in props if isinstance(props, list) else [props]:
                for value in prop.dts:
                    # List parameters (TZID) belong to the property, not its items.
                    if 'TZID' in prop.params and isinstance(value.dt, datetime) and value.dt.tzinfo is None:
                        raise CalendarError("CalDAV returned an explicit unresolved timezone; timing cannot be inferred safely.")
                    if time_kind(value) != kind:
                        raise CalendarError("CalDAV recurrence date semantics do not match its event.")
        groups.setdefault(row.uid, []).append((component, row, kind))
    for group in groups.values():
        if len({kind for _, _, kind in group}) != 1:
            raise CalendarError("CalDAV recurrence time semantics are inconsistent.")
        recurring = any(c.get('RRULE') is not None or c.get('RDATE') is not None for c, _, _ in group)
        if not recurring or bounds is None:
            for component, row, _ in group:
                yield component, row
            continue
        kind = group[0][2]
        expansion_bounds = local_bounds if kind == 'floating' else bounds
        if expansion_bounds is None or expansion_bounds[1] <= expansion_bounds[0]:
            raise CalendarError("Floating event filtering requires an increasing local wall-clock interval.")
        isolated = ICalendar()
        isolated.add('VERSION', '2.0')
        for zone in calendar.walk('VTIMEZONE'):
            isolated.add_component(zone)
        for component, _, _ in group:
            isolated.add_component(component)
        for component in cancelled.get(group[0][1].uid, []):
            isolated.add_component(component)
        # Direct CalendarQuery avoids of()'s implicit X-WR-TIMEZONE conversion.
        expanded = CalendarQuery(isolated).between(*expansion_bounds)
        if len(expanded) > MAX_EVENTS:
            raise CalendarError("Too many events; request a shorter range.")
        for component in expanded:
            yield component, checked_normalize(component, info, isolated, 'expanded', secrets)


class CalendarProvider:
    def __init__(self, settings, client_factory=open_client):
        self.settings = settings
        self.client_factory = client_factory
        from .event_ids import EventIDs
        self.event_ids = EventIDs(settings)

    @contextmanager
    def connection(self):
        client = None
        try:
            client = self.client_factory(self.settings)
            yield client
            if isinstance(client.session, ReadSession) and getattr(client.session, 'failed', False):
                raise CalendarError("CalDAV encountered a transport failure; partial results are withheld.")
        except CalendarError:
            raise
        except daverror.AuthorizationError:
            raise CalendarError("iCloud Calendar authentication or authorization was rejected; check account access.") from None
        except (TimeoutError, niquests.exceptions.Timeout):
            raise CalendarError("CalDAV request timed out; retry later.") from None
        except niquests.exceptions.ConnectionError:
            raise CalendarError("CalDAV server is unreachable or TLS verification failed.") from None
        except daverror.NotFoundError:
            raise CalendarError("Calendar event was not found.") from None
        except Exception:
            raise CalendarError("CalDAV request or response could not be processed safely.") from None
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass  # Never expose upstream close diagnostics.

    def discover(self, client):
        calendars = client.principal().calendars()
        if len(calendars) > 100:
            raise CalendarError("Too many calendars; narrow the account configuration.")
        pairs = [(calendar_info(c), c) for c in calendars]
        if len({info.id for info, _ in pairs}) != len(pairs):
            raise CalendarError("CalDAV discovery returned duplicate calendar identifiers.")
        return pairs

    def list_calendars(self):
        with self.connection() as client:
            return Calendars(calendars=[info for info, _ in self.discover(client)])

    def get_timezone_diagnostic(self, calendar_id):
        from .timezone_diagnostic import inspect_timezone
        if not isinstance(calendar_id, str) or not re.fullmatch(r"[a-f0-9]{64}", calendar_id):
            raise CalendarError("Invalid calendar_id; use an opaque ID from calendar_list_calendars.")
        with self.connection() as client:
            pairs = [(info, c) for info, c in self.discover(client) if info.id == calendar_id]
            if not pairs:
                raise CalendarError("Selected calendar was not found; list calendars again.")
            _, calendar = pairs[0]
            properties = calendar.get_properties([cdav.CalendarTimeZone()], depth=0)
            return inspect_timezone(properties.get(cdav.CalendarTimeZone.tag),
                                    (self.settings.username, self.settings.password.get_secret_value()))

    def create_event(self, calendar_id, title, start, end, idempotency_key, location=None, description=None, all_day=False, floating=False):
        from .create import create
        return create(self, calendar_id, title, start, end, idempotency_key, location, description, all_day, floating)

    def update_event(self, event_id, title, start, end, location=None, description=None, all_day=False, floating=False):
        from .mutate import update
        return update(self, event_id, title, start, end, location, description, all_day, floating)

    def delete_event(self, event_id):
        from .mutate import delete
        return delete(self, event_id)

    def list_events(self, start_datetime, end_datetime, calendar_id=None):
        start, end = instant(start_datetime), instant(end_datetime)
        if end <= start or end - start > timedelta(days=366):
            raise CalendarError("Event range must be increasing and at most 366 days.")
        local_start = datetime.fromisoformat(start_datetime.replace('Z', '+00:00')).replace(tzinfo=None)
        local_end = datetime.fromisoformat(end_datetime.replace('Z', '+00:00')).replace(tzinfo=None)
        with self.connection() as client:
            pairs = self.discover(client)
            if calendar_id is not None:
                pairs = [(info, c) for info, c in pairs if info.id == calendar_id]
                if not pairs:
                    raise CalendarError("Selected calendar was not found; list calendars again.")
            results = {}
            for info, calendar in pairs:
                client.session.diagnostic_calendar_info = info
                # Buffer date boundaries to avoid library/server timezone treatment
                # losing all-day events; the explicit overlap filter is authoritative.
                resources = calendar.search(start=start - timedelta(days=1), end=end + timedelta(days=1), event=True, expand=False, post_filter=False)
                if len(resources) > MAX_EVENTS:
                    raise CalendarError("Too many events; request a shorter range.")
                for resource in resources:
                    from .event_ids import relative, occurrence
                    filename = relative(calendar.url, resource.url)
                    for component, row in normalized_events(resource, info, (self.settings.username, self.settings.password.get_secret_value()),
                            (start - timedelta(days=1), end + timedelta(days=1)),
                            (local_start - timedelta(days=1), local_end + timedelta(days=1))):
                        if row is None:
                            continue
                        # All-day dates use the caller's offset for range overlap.
                        offset = datetime.fromisoformat(start_datetime.replace('Z', '+00:00')).tzinfo
                        a = datetime.combine(row.start, datetime.min.time(), offset) if row.all_day else row.start
                        b = datetime.combine(row.end, datetime.min.time(), offset) if row.all_day else row.end
                        filter_start, filter_end = start, end
                        if row.floating:
                            if local_end <= local_start:
                                raise CalendarError("Floating event filtering requires an increasing local wall-clock interval.")
                            filter_start, filter_end = local_start, local_end
                        if (a < filter_end and b > filter_start) or (a == b and filter_start <= a < filter_end):
                            row = row.model_copy(update={'event_id': self.event_ids.encode(info.id, filename, row.uid, occurrence(component))})
                            results[row.event_id] = row
                        if len(results) > MAX_EVENTS:
                            raise CalendarError("Too many events; request a shorter range.")
            return Events(events=sorted(results.values(), key=lambda e: (e.start.isoformat(), e.event_id)))

    def get_event(self, event_id):
        from types import SimpleNamespace
        from .event_ids import destination, occurrence
        handle = self.event_ids.decode(event_id)
        calendar_id, uid, identity = handle['c'], handle['u'], handle['o']
        with self.connection() as client:
            pairs = [(info, c) for info, c in self.discover(client) if info.id == calendar_id]
            if not pairs:
                raise CalendarError("Selected calendar was not found; list calendars again.")
            info, calendar = pairs[0]
            client.session.diagnostic_calendar_info = info
            target = destination(calendar.url, handle['r'])
            if not isinstance(client.session, ReadSession):
                raise CalendarError('Resource read-back requires the guarded CalDAV transport.')
            with client.session.resource_get_scope(target):
                response = client.request(target, method='GET')
            if response.status != 200:
                raise ResourceGetError(response.status)
            resource = SimpleNamespace(data=response.raw)
            secrets = (self.settings.username, self.settings.password.get_secret_value())
            # Exhaust validation before selecting any component.
            list(normalized_events(resource, info, secrets))
            calendar = ICalendar.from_ical(resource.data)
            # Match overrides by original RECURRENCE-ID, even when moved far away.
            for component in calendar.walk('VEVENT'):
                if str(component.get('UID', '')) == uid and occurrence(component) == identity:
                    if component.get('STATUS') == 'CANCELLED':
                        raise CalendarError('Calendar event or recurrence was not found.')
                    if identity is not None or not any(component.get(n) is not None for n in ('RRULE', 'RDATE')):
                        row = normalize(component, info)
                        return row.model_copy(update={'event_id': event_id})
                    raise CalendarError('Select a recurrence instance using calendar_list_events first.')
            if identity is not None:
                value = identity['value']
                at = datetime.fromisoformat(value) if identity['kind'] != 'date' else datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
                try:
                    bounds = (at - timedelta(days=2), at + timedelta(days=2))
                except OverflowError:
                    raise CalendarError('Recurrence date is outside the supported range.') from None
                for component, row in normalized_events(resource, info, secrets, bounds, bounds):
                    if row is not None and row.uid == uid and occurrence(component) == identity:
                        return row.model_copy(update={'event_id': event_id})
            raise CalendarError("Calendar event or recurrence was not found.")


def configured_provider():
    settings = Settings.from_env(os.environ)
    if settings is None:
        raise CalendarError("CalDAV is disabled; configure the optional iCloud settings first.")
    return CalendarProvider(settings)
