"""Safe, exact-resource CalDAV update/delete operations."""
from datetime import datetime, timezone

from icalendar import Calendar

from .config import CalendarError
from .create import emoji_title, text, times
from .event_ids import destination
from .provider import ReadSession, normalize, normalized_events


def _request(client, method, target, **kwargs):
    # Keep raw resource bytes: DAVResponse normalizes CRLF, which would break
    # occurrence deletion's byte-preservation guarantee. Use DAVClient's auth
    # and transport settings without bypassing the existing one-shot guards.
    return client.session.request(
        method, target, auth=client.auth, timeout=client.timeout,
        verify=client.ssl_verify_cert, cert=client.ssl_cert, **kwargs,
    )


def _replace(component, name, value):
    if name in component:
        del component[name]
    if value is not None:
        component.add(name, value)


def update(provider, event_id, title, start, end, location=None, description=None, all_day=False, floating=False):
    summary = emoji_title(title)
    for value, name, limit in ((location, "location", 1000), (description, "description", 10000)):
        if value is not None:
            text(value, name, limit, multiline=name == "description")
    a, b = times(start, end, all_day, floating)

    with provider.connection() as client:
        handle = provider.event_ids.decode(event_id)
        if handle["o"] is not None:
            raise CalendarError("Updating a recurrence instance is not supported safely; use a standalone event.")
        pairs = [(info, c) for info, c in provider.discover(client) if info.id == handle["c"]]
        if not pairs:
            raise CalendarError("Selected calendar was not found; list calendars again.")
        info, caldav_calendar = pairs[0]
        if not isinstance(client.session, ReadSession):
            raise CalendarError("Calendar update requires the existing guarded CalDAV transport.")
        target = destination(caldav_calendar.url, handle["r"])

        client.session.diagnostic_calendar_info = info
        with client.session.resource_get_scope(target):
            response = _request(client, "GET", target)
        etag = response.headers.get("ETag")
        raw = response.content
        response.close()
        if not isinstance(etag, str) or not etag:
            raise CalendarError("Calendar resource did not provide an ETag; update was not attempted.")

        resource = Calendar.from_ical(raw)
        secrets = (provider.settings.username, provider.settings.password.get_secret_value())
        list(normalized_events(type("Resource", (), {"data": raw})(), info, secrets))
        events = [component for component in resource.walk("VEVENT") if str(component.get("UID", "")) == handle["u"]]
        if len(events) != 1:
            raise CalendarError("Calendar event could not be targeted uniquely.")
        component = events[0]
        if any(component.get(name) is not None for name in ("RRULE", "RDATE", "RECURRENCE-ID")):
            raise CalendarError("Updating recurring events is not supported safely by this tool.")

        for secret in secrets:
            if secret and secret in (summary + (location or "") + (description or "")):
                raise CalendarError("Event text must not contain configured credentials.")

        _replace(component, "SUMMARY", summary)
        _replace(component, "DTSTART", a)
        _replace(component, "DTEND", b)
        if "DURATION" in component:
            del component["DURATION"]
        _replace(component, "LOCATION", location)
        _replace(component, "DESCRIPTION", description)
        _replace(component, "DTSTAMP", datetime.now(timezone.utc).replace(microsecond=0))

        expected = normalize(component, info)
        payload = resource.to_ical()
        with client.session.mutation_scope("PUT", target, etag, payload):
            result = _request(
                client, "PUT", target,
                data=payload,
                headers={"If-Match": etag, "Content-Type": "text/calendar; charset=utf-8"},
            )
        result.close()

        with client.session.resource_get_scope(target):
            verified = _request(client, "GET", target)
        verify_raw = verified.content
        verified.close()
        verified_calendar = Calendar.from_ical(verify_raw)
        verified_events = [
            event for event in verified_calendar.walk("VEVENT")
            if str(event.get("UID", "")) == handle["u"]
        ]
        if len(verified_events) != 1:
            raise CalendarError("Calendar update read-back could not be verified.")
        actual = normalize(verified_events[0], info)
        if actual is None or any(
            getattr(actual, field) != getattr(expected, field)
            for field in ("uid", "title", "start", "end", "location", "description", "all_day", "floating")
        ):
            raise CalendarError("Calendar update read-back did not match the requested event.")
        return actual.model_copy(update={"event_id": event_id})


def delete(provider, event_id):
    with provider.connection() as client:
        handle = provider.event_ids.decode(event_id)
        pairs = [(info, c) for info, c in provider.discover(client) if info.id == handle["c"]]
        if not pairs:
            raise CalendarError("Selected calendar was not found; list calendars again.")
        info, caldav_calendar = pairs[0]
        if not isinstance(client.session, ReadSession):
            raise CalendarError("Calendar delete requires the existing guarded CalDAV transport.")
        target = destination(caldav_calendar.url, handle["r"])

        client.session.diagnostic_calendar_info = info
        with client.session.resource_get_scope(target):
            response = _request(client, "GET", target)
        etag = response.headers.get("ETag")
        raw = response.content
        response.close()
        if not isinstance(etag, str) or not etag:
            raise CalendarError("Calendar resource did not provide an ETag; delete was not attempted.")

        resource = Calendar.from_ical(raw)
        secrets = (provider.settings.username, provider.settings.password.get_secret_value())
        list(normalized_events(type("Resource", (), {"data": raw})(), info, secrets))
        if handle["o"] is not None:
            import re
            if not re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', etag):
                raise CalendarError("Calendar resource did not provide a usable strong ETag; delete was not attempted.")
            from .delete_occurrence import payload_for_occurrence
            payload = payload_for_occurrence(raw, resource, handle)
            with client.session.mutation_scope("PUT", target, etag, payload):
                try:
                    result = _request(
                        client, "PUT", target, data=payload,
                        headers={"If-Match": etag, "Content-Type": "text/calendar; charset=utf-8"},
                    )
                    status = result.status_code
                    result.close()
                    if status not in (200, 204):
                        raise CalendarError("CalDAV occurrence deletion outcome is ambiguous; no automatic retry was performed.")
                except CalendarError:
                    raise
                except Exception:
                    raise CalendarError("CalDAV occurrence deletion outcome is ambiguous; no automatic retry was performed.") from None
            return {"deleted": True, "event_id": event_id}
        events = [component for component in resource.walk("VEVENT") if str(component.get("UID", "")) == handle["u"]]
        if len(events) != 1:
            raise CalendarError("Calendar event could not be targeted uniquely.")
        if any(events[0].get(name) is not None for name in ("RRULE", "RDATE", "RECURRENCE-ID")):
            raise CalendarError("Deleting recurring events is not supported safely by this tool.")

        with client.session.mutation_scope("DELETE", target, etag):
            result = _request(client, "DELETE", target, headers={"If-Match": etag})
        result.close()
        return {"deleted": True, "event_id": event_id}
