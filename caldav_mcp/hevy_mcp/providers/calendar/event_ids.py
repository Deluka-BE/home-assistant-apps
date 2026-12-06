"""Internal v2 handles: deterministic authenticated encryption, never plain hrefs."""
import base64
from datetime import date, datetime, timezone
import hashlib
import json
import re
from urllib.parse import unquote, urlsplit, urlunsplit

from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

from .config import CalendarError, safe_url

PREFIX = 'ce2.'
MAX_ID = 4096
AAD = [b'hevy-personal-mcp/calendar-resource-id/v2']


def invalid():
    return CalendarError('Invalid event_id; obtain a new ID using calendar_list_events.')


def locator(value):
    # Only direct children. Preserve safe percent encoding without decode/re-encode
    # ambiguity; reject encoded delimiters, dots and nested percent escapes.
    if not isinstance(value, str) or not 1 <= len(value) <= 1024:
        raise invalid()
    if not re.fullmatch(r'(?:[A-Za-z0-9_~.@+-]|\.|%[0-9A-Fa-f]{2})+', value):
        raise invalid()
    if value in ('.', '..') or ':' in value:
        raise invalid()
    for escape in re.findall(r'%([0-9A-Fa-f]{2})', value):
        c = chr(int(escape, 16))
        if ord(c) < 32 or ord(c) == 127 or c in '/\\.%?#:':
            raise invalid()
    try:
        decoded = unquote(value, errors='strict')
        if any(ord(c) < 32 or ord(c) == 127 for c in decoded):
            raise invalid()
    except UnicodeError:
        raise invalid() from None
    return value


def destination(collection, filename):
    filename = locator(filename)
    base = normalized_url(collection)
    if not safe_url(base) or not base.endswith('/'):
        raise invalid()
    parsed = urlsplit(base)
    if '\\' in parsed.path or any(unquote(p) in ('.', '..') for p in parsed.path.split('/')):
        raise invalid()
    target = base + filename
    p = urlsplit(target)
    if not safe_url(target) or (p.scheme, p.netloc) != (parsed.scheme, parsed.netloc) or p.path.rsplit('/', 1)[0] + '/' != parsed.path:
        raise invalid()
    return target


def relative(collection, resource_url):
    base, target = normalized_url(collection), normalized_url(resource_url)
    if not target.startswith(base):
        raise invalid()
    filename = target[len(base):]
    if destination(base, filename) != target:
        raise invalid()
    return filename


def normalized_url(value):
    value = str(value)
    if not safe_url(value):
        raise invalid()
    p = urlsplit(value)
    try:
        decoded = unquote(p.path, errors='strict')
    except UnicodeError:
        raise invalid() from None
    if ('\\' in p.path or re.search(r'%(?:2f|5c|25)', p.path, re.I)
            or any(part in ('.', '..') for part in decoded.split('/'))
            or any(ord(c) < 32 or ord(c) == 127 for c in decoded)):
        raise invalid()
    return urlunsplit(('https', p.hostname, p.path, '', ''))


def occurrence(component):
    prop = component.get('RECURRENCE-ID')
    if prop is None:
        return None
    value = prop.dt
    if isinstance(value, datetime):
        if value.tzinfo is None:
            if 'TZID' in prop.params:
                raise invalid()
            return {'kind': 'floating', 'value': value.isoformat()}
        return {'kind': 'absolute', 'value': value.astimezone(timezone.utc).isoformat()}
    if isinstance(value, date):
        return {'kind': 'date', 'value': value.isoformat()}
    raise invalid()


def validate(payload):
    if not isinstance(payload, dict) or set(payload) != {'v', 'c', 'r', 'u', 'o'} or type(payload['v']) is not int or payload['v'] != 2:
        raise invalid()
    if not isinstance(payload['c'], str) or not re.fullmatch(r'[a-f0-9]{64}', payload['c']):
        raise invalid()
    locator(payload['r'])
    uid = payload['u']
    if not isinstance(uid, str) or not 1 <= len(uid) <= 512 or not uid.strip() or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in uid):
        raise invalid()
    o = payload['o']
    if o is not None:
        if not isinstance(o, dict) or set(o) != {'kind', 'value'} or not isinstance(o['value'], str) or len(o['value']) > 40:
            raise invalid()
        kind, value = o['kind'], o['value']
        try:
            if kind == 'date':
                parsed = date.fromisoformat(value)
            elif kind in ('floating', 'absolute'):
                parsed = datetime.fromisoformat(value)
                if (parsed.tzinfo is None) != (kind == 'floating'):
                    raise ValueError()
                if kind == 'absolute':
                    parsed = parsed.astimezone(timezone.utc)
            else:
                raise ValueError()
            if parsed.isoformat() != value:
                raise ValueError()
        except (ValueError, TypeError, OverflowError):
            raise invalid() from None
    return payload


class EventIDs:
    def __init__(self, settings):
        # Domain-separated key, stable across process/container restarts. Password
        # rotation intentionally invalidates old handles; no credentials in payload.
        key = HKDF(algorithm=hashes.SHA256(), length=64,
                   salt=b'hevy-calendar-event-id-v2',
                   info=hashlib.sha256(settings.username.encode()).digest()).derive(
                       settings.password.get_secret_value().encode())
        self.cipher = AESSIV(key)
        self.secrets = (settings.username, settings.password.get_secret_value())

    def encode(self, calendar_id, filename, uid, identity):
        payload = validate({'v': 2, 'c': calendar_id, 'r': filename, 'u': uid, 'o': identity})
        if any(secret and secret in field for secret in self.secrets for field in (filename, uid)):
            raise invalid()
        raw = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode()
        wire = PREFIX + base64.urlsafe_b64encode(self.cipher.encrypt(raw, AAD)).decode().rstrip('=')
        if len(wire) > MAX_ID:
            raise invalid()
        return wire

    def decode(self, wire):
        if not isinstance(wire, str) or not 1 <= len(wire) <= MAX_ID:
            raise invalid()
        if not wire.startswith(PREFIX):
            # Recognize only the exact old shape, never run its UID lookup.
            try:
                raw = base64.b64decode(wire + '=' * (-len(wire) % 4), altchars=b'-_', validate=True)
                old = json.loads(raw)
                if (isinstance(old, list) and len(old) == 3 and isinstance(old[0], str)
                        and re.fullmatch(r'[a-f0-9]{64}', old[0]) and isinstance(old[1], str) and old[1]
                        and (old[2] is None or isinstance(old[2], str))):
                    raise CalendarError('Legacy event_id is no longer supported; obtain a new ID using calendar_list_events.')
            except CalendarError:
                raise
            except Exception:
                pass
            raise invalid()
        try:
            encoded = wire[len(PREFIX):]
            if not re.fullmatch(r'[A-Za-z0-9_-]+', encoded):
                raise ValueError()
            data = base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True)
            if base64.urlsafe_b64encode(data).decode().rstrip('=') != encoded:
                raise ValueError()
            raw = self.cipher.decrypt(data, AAD)
            return validate(json.loads(raw))
        except Exception:
            raise invalid() from None
