"""Bounded REPORT errors: never serialize upstream strings or XML text."""
from lxml import etree

MAX_BODY = 16 * 1024
MAX_MESSAGE = 512
CONTENT_TYPES = frozenset({'application/xml', 'text/xml', 'text/html', 'text/plain', 'text/calendar', 'application/json'})
ERRORS = {
    'DAV:': frozenset({'need-privileges', 'supported-report', 'valid-resourcetype',
                      'resource-must-be-null', 'number-of-matches-within-limits',
                      'propfind-finite-depth', 'cannot-modify-protected-property',
                      'lock-token-submitted', 'no-conflicting-lock', 'quota-not-exceeded'}),
    'urn:ietf:params:xml:ns:caldav': frozenset({
        'supported-collation', 'valid-filter', 'supported-filter',
        'valid-calendar-data', 'supported-calendar-data', 'valid-calendar-object-resource',
        'calendar-collection-location-ok', 'no-uid-conflict', 'max-resource-size',
        'min-date-time', 'max-date-time', 'max-instances', 'max-attendees-per-instance',
        'supported-calendar-component', 'valid-timezone', 'calendar-timezone',
    }),
}


def report_failure(response):
    status = response.status_code
    status = str(status) if type(status) is int and 400 <= status <= 599 else 'unknown'
    # Parameters, arbitrary MIME tokens and optional headers can contain secrets.
    raw_type = response.headers.get('Content-Type', '')
    content_type = 'absent' if not raw_type else 'withheld'
    if isinstance(raw_type, str) and len(raw_type) <= 256:
        candidate = raw_type.split(';', 1)[0].strip().lower()
        if candidate in CONTENT_TYPES:
            content_type = candidate
    codes = set()
    dav_error = 'unknown'
    parse_status = 'unavailable'
    try:
        body = response.content
        if len(body) > MAX_BODY:
            parse_status = 'too_large'
        elif not body:
            parse_status = 'empty'
        elif b'<!DOCTYPE' in body.upper() or b'<!ENTITY' in body.upper():
            parse_status = 'unsafe_xml'
        else:
            root = etree.fromstring(body, etree.XMLParser(resolve_entities=False, no_network=True, recover=False, huge_tree=False))
            parse_status = 'parsed'
            errors = list(root.iter('{DAV:}error'))
            dav_error = 'yes' if errors else 'no'
            # Emit only a fixed vocabulary of namespace-qualified preconditions.
            # Unknown tags/text/attributes/hrefs are NEVER copied to the message.
            candidates = [child for error in errors for child in error]
            if not errors:
                candidates = [root]
            for element in candidates:
                if not isinstance(element.tag, str):
                    continue
                name = etree.QName(element)
                if name.localname in ERRORS.get(name.namespace, ()):
                    prefix = 'DAV' if name.namespace == 'DAV:' else 'CALDAV'
                    codes.add(prefix + ':' + name.localname)
                else:
                    codes.add('other_withheld')
    except Exception:
        # No exception text: parser diagnostics may contain the response body.
        parse_status = 'malformed_or_unreadable'
        dav_error = 'unknown'
        codes.clear()
    message = ('CalDAV REPORT failed: status=' + status + '; dav_error=' + dav_error
               + '; error_codes=' + (','.join(sorted(codes)[:4]) or 'none')
               + '; content_type=' + content_type + '; error_body=' + parse_status)
    return message[:MAX_MESSAGE]
