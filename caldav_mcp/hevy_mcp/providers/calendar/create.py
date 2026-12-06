"""Create one event with conditional PUT, deterministic identity, verified read-back."""
from datetime import date, datetime, timezone
import re
import unicodedata
from uuid import UUID, uuid5, NAMESPACE_URL
from icalendar import Calendar, Event
from .config import CalendarError
from .emoji_data import PREFIXES

MAPPING = (
    (("fitness", "krachttraining", "workout"), "🏋️"),
    (("lopen", "hardlopen", "joggen", "running"), "🏃"),
    (("indaver", "hooge maey"), "👷"),
    (("bloeddonatie", "bloed doneren"), "🩸"),
    (("oogarts", "oftalmoloog"), "👁️"),
    (("tandarts", "dentist"), "🦷"),
    (("garage", "autokeuring"), "🚗"),
    (("kapper", "kapsalon"), "✂️"),
    (("efteling", "pretpark"), "🎢"),
    (("winkelen", "boodschappen", "shopping"), "🛒"),
)


class CreateError(CalendarError):
    pass


def text(value, name, limit, multiline=False):
    if not isinstance(value, str) or len(value) > limit:
        raise CalendarError(f"{name} must be text of at most {limit} characters.")
    if any(unicodedata.category(c) in {"Cs", "Cc"} and not (multiline and c in "\n\t") for c in value):
        raise CalendarError(f"{name} contains unsupported control characters.")
    return value


def emoji_title(title):
    title = text(title, "title", 500)
    if not ''.join(c for c in title if not c.isspace() and unicodedata.category(c) not in {'Cf','Mn','Me'}):
        raise CalendarError("title must not be empty or whitespace-only.")
    if title.startswith(PREFIXES):
        return title  # Preserve the supplied emoji/ZWJ/modifier sequence and text exactly.
    title = title.strip()
    normalized = unicodedata.normalize('NFKC', title).casefold()
    for words, emoji in MAPPING:
        if any(re.search(r'(?<!\w)'+re.escape(word)+r'(?!\w)', normalized) for word in words):
            return emoji + ' ' + title
    return '📅 ' + title


def times(start, end, all_day, floating):
    if type(all_day) is not bool or type(floating) is not bool or all_day and floating:
        raise CalendarError("all_day and floating must be booleans and cannot both be true.")
    try:
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError()
        if all_day:
            if not all(re.fullmatch(r'\d{4}-\d{2}-\d{2}', v) for v in (start,end)):
                raise ValueError()
            a,b = date.fromisoformat(start),date.fromisoformat(end)
        else:
            suffix = '' if floating else r'(?:Z|[+-]\d{2}:\d{2})'
            pattern = r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?' + suffix
            if not all(re.fullmatch(pattern,v) for v in (start,end)):
                raise ValueError()
            # Reject invalid offsets rather than datetime.fromisoformat normalizing them.
            if not floating:
                for v in (start,end):
                    if v[-1] != 'Z' and (int(v[-5:-3]) > 23 or int(v[-2:]) > 59):
                        raise ValueError()
            a,b = (datetime.fromisoformat(v.replace('Z','+00:00')) for v in (start,end))
            if not floating:
                a,b = a.astimezone(timezone.utc),b.astimezone(timezone.utc)
        if b <= a:
            raise CalendarError("end must be strictly after start; all-day end is exclusive.")
        return a,b
    except CalendarError:
        raise
    except (TypeError,ValueError,OverflowError):
        raise CalendarError("Use YYYY-MM-DD for all_day; ISO datetimes with explicit offsets otherwise; offset-free datetimes require floating=true. Fractional seconds are not supported.") from None


def create(provider, calendar_id, title, start, end, idempotency_key, location=None, description=None, all_day=False, floating=False):
    from .provider import ReadSession, normalize, safe_url
    if not isinstance(calendar_id,str) or not re.fullmatch(r'[a-f0-9]{64}',calendar_id):
        raise CalendarError("Invalid calendar_id; use an opaque ID from calendar_list_calendars.")
    try:
        key = UUID(idempotency_key)
        if key.version != 4 or str(key) != idempotency_key:
            raise ValueError()
    except (ValueError,TypeError,AttributeError):
        raise CalendarError("idempotency_key must be a canonical UUIDv4; reuse it and identical inputs for every retry of this creation.") from None
    summary = emoji_title(title)
    for value,name,limit in ((location,'location',1000),(description,'description',10000)):
        if value is not None:
            text(value,name,limit,multiline=name=='description')
    a,b = times(start,end,all_day,floating)
    secrets = (provider.settings.username,provider.settings.password.get_secret_value())
    if any(secret and secret in value for secret in secrets for value in (summary,location or '',description or '')):
        raise CalendarError("Event text must not contain configured credentials.")
    identity = uuid5(NAMESPACE_URL, 'hevy-personal-mcp/calendar-create/'+calendar_id+'/'+str(key))
    uid = str(identity)+'@hevy-personal-mcp'
    resource = Calendar()
    resource.add('VERSION','2.0'); resource.add('PRODID','-//Hevy Personal MCP//Calendar Create//EN')
    component = Event()
    for name,value in (('UID',uid),('DTSTAMP',datetime.now(timezone.utc).replace(microsecond=0)),
                       ('DTSTART',a),('DTEND',b),('SUMMARY',summary)):
        component.add(name,value)
    if location is not None: component.add('LOCATION',location)
    if description is not None: component.add('DESCRIPTION',description)
    resource.add_component(component)
    payload = resource.to_ical()
    attempted = False
    try:
        with provider.connection() as client:
            pairs = [(info,c) for info,c in provider.discover(client) if info.id == calendar_id]
            if not pairs:
                raise CalendarError("Selected calendar was not found; list calendars again.")
            info,calendar = pairs[0]
            if not isinstance(client.session,ReadSession):
                raise CalendarError("Calendar create requires the existing guarded CalDAV transport.")
            target = str(calendar.url).rstrip('/')+'/'+str(identity)+'.ics'
            if not safe_url(target):
                raise CalendarError("Discovered calendar has an unsupported destination.")
            expected = normalize(component,info)
            with client.session.create_scope(target,payload):
                attempted = True
                response = client.put(target,payload,headers={'If-None-Match':'*','Content-Type':'text/calendar; charset=utf-8'})
            if response.status not in (201,412):
                raise CreateError("Creation not confirmed; retry only with the same idempotency_key and identical inputs. No automatic retry was performed.")
            fetched = client.request(target, method='GET')
            calendar_data = Calendar.from_ical(fetched.raw)
            components = calendar_data.walk('VEVENT')
            if len(components) != 1 or any(components[0].get(n) is not None for n in ('RRULE','RDATE','RECURRENCE-ID','ATTENDEE','ORGANIZER')):
                raise CreateError("Create read-back could not be verified; reuse the same idempotency_key, never create a replacement blindly.")
            actual = normalize(components[0],info)
            if actual != expected:
                raise CreateError("Idempotency conflict or changed read-back: existing resource does not match this request. No existing event was overwritten.")
            if any(secret and secret in actual.model_dump_json() for secret in secrets):
                raise CreateError("Create read-back rejected because it contains configured credentials.")
            from .event_ids import relative
            return actual.model_copy(update={'event_id': provider.event_ids.encode(info.id, relative(calendar.url, target), actual.uid, None)})
    except CreateError:
        raise
    except Exception:
        if attempted:
            raise CreateError("Creation not confirmed; it may already exist. Retry only with the same idempotency_key and identical inputs. No automatic retry was performed.") from None
        raise
