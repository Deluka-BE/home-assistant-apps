"""Occurrence mutations through the guarded transport; synthetic HTTP only."""
import base64
from copy import deepcopy
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from icalendar import Calendar
from recurring_ical_events import CalendarQuery

from hevy_mcp.providers.calendar import provider
from hevy_mcp.providers.calendar.config import CalendarError
from hevy_mcp.providers.calendar.event_ids import occurrence
from tests import test_calendar_create, test_calendar


class DeleteOccurrenceTests(TestCase):
    def setUp(self):
        self.f = test_calendar_create.CreateTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.target = str(self.f.calendar.url) + 'series.ics'
        self.etag = '"revision-1"'
        self.status = 204
        self.timeout = None
        self.puts = []
        self.transport = patch.object(provider.niquests.Session, 'request', side_effect=self.http)
        self.transport.start()
        self.addCleanup(self.transport.stop)
        self.raw = self.make()

    def make(self, start='DTSTART:20261023T100000Z', end='DTEND:20261023T110000Z',
             rule='RRULE:FREQ=DAILY;COUNT=5\r\n', extra=''):
        return test_calendar.event(start, end, rule + extra).data.encode()

    def http(self, method, url, **kw):
        if method == 'REPORT':
            self.f.store[self.target] = self.raw
            return self.f.http(method, url, **kw)
        self.f.calls.append((method, str(url), kw))
        self.assertEqual(str(url), self.target)
        self.assertFalse(kw['allow_redirects'])
        r = provider.niquests.Response()
        r.status_code = 200 if method == 'GET' else self.status
        r._content = self.raw if method == 'GET' else b''
        r.headers['Content-Type'] = 'text/calendar'
        if method == 'GET':
            if self.etag is not None:
                r.headers['ETag'] = self.etag
        elif method == 'PUT':
            self.assertEqual(kw['headers']['If-Match'], self.etag)
            self.assertEqual(kw['headers']['Content-Type'], 'text/calendar; charset=utf-8')
            self.puts.append(kw['data'])
            if self.timeout == 'before':
                raise provider.niquests.exceptions.Timeout('fabricated-private-secret')
            if 200 <= self.status < 300:
                self.raw = kw['data']
            if self.timeout == 'after':
                raise provider.niquests.exceptions.Timeout('fabricated-private-secret')
        elif method == 'DELETE':
            self.raw = b''
        else:
            raise AssertionError(method)
        return r

    def expanded(self):
        cal = Calendar.from_ical(self.raw)
        first = cal.walk('VEVENT')[0]['DTSTART'].dt
        aware = isinstance(first, datetime) and first.tzinfo is not None
        bounds = tuple(datetime.fromisoformat(x + ('+00:00' if aware else ''))
                       for x in ('2026-10-01T00:00:00', '2026-12-01T00:00:00'))
        # Expand generated occurrences, then overlay detached identities. The
        # pinned engine otherwise hides an explicit override when the master
        # already has its EXDATE; RFC exception identity must win in this test.
        detached = [c for c in cal.walk('VEVENT') if c.get('RECURRENCE-ID') is not None]
        for c in detached:
            cal.subcomponents.remove(c)
        rows = CalendarQuery(cal).between(*bounds)
        for override in detached:
            key = (str(override['UID']), occurrence(override))
            rows = [c for c in rows if (str(c['UID']), occurrence(c)) != key]
            if override.get('STATUS') != 'CANCELLED':
                rows.append(override)
        result = {}
        for row in rows:
            key = (str(row['UID']), str(occurrence(row)))
            self.assertNotIn(key, result)
            semantic = deepcopy(row)
            for name in ('RRULE', 'RDATE', 'EXDATE'):
                if name in semantic:
                    del semantic[name]
            result[key] = semantic.to_ical()
        return rows, result

    def handle(self, row):
        return self.f.p.event_ids.encode(self.f.info.id, 'series.ics', str(row['UID']), occurrence(row))

    def assert_deletion(self, index=2):
        rows, before = self.expanded()
        row = rows[index]
        token = self.handle(row)
        selected = (str(row['UID']), str(occurrence(row)))
        result = self.f.p.delete_event(token)
        self.assertEqual(result, {'deleted': True, 'event_id': token})
        _, after = self.expanded()
        self.assertEqual(after, {key: value for key, value in before.items() if key != selected})
        self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])
        self.assertEqual(len(self.puts), 1)
        return token

    def assert_rejected(self, token, regex=None):
        before = self.raw
        with self.assertRaisesRegex(CalendarError, regex or '.'):
            self.f.p.delete_event(token)
        self.assertEqual(self.raw, before)
        self.assertFalse(self.puts)
        self.assertNotIn('DELETE', [m for m, _, _ in self.f.calls])

    def test_middle_count(self):
        self.assert_deletion()

    def test_first(self):
        self.assert_deletion(0)
        self.assertIn(b'DTSTART:20261023T100000Z', self.raw)

    def test_last(self):
        self.assert_deletion(-1)

    def test_until(self):
        self.raw = self.make(rule='RRULE:FREQ=DAILY;UNTIL=20261027T100000Z\r\n')
        self.assert_deletion()
        self.assertIn(b'UNTIL=20261027T100000Z', self.raw)

    def test_existing_exdate(self):
        self.raw = self.make(extra='EXDATE:20261024T100000Z,20261026T100000Z\r\n')
        self.assert_deletion(1)
        self.assertIn(b'EXDATE:20261024T100000Z,20261026T100000Z\r\n', self.raw)

    def test_rdate_only(self):
        self.raw = self.make(rule='RDATE:20261024T100000Z,20261026T100000Z\r\n')
        self.assert_deletion(1)

    def test_rdate_and_rrule(self):
        self.raw = self.make(extra='RDATE:20261030T100000Z\r\n')
        self.assert_deletion(-1)

    def test_all_day(self):
        self.raw = self.make('DTSTART;VALUE=DATE:20261023', 'DTEND;VALUE=DATE:20261024')
        self.assert_deletion()
        self.assertIn(b'EXDATE;VALUE=DATE:20261025', self.raw)

    def test_utc(self):
        self.assert_deletion()
        self.assertIn(b'EXDATE:20261025T100000Z', self.raw)

    def test_floating(self):
        self.raw = self.make('DTSTART:20261023T100000', 'DTEND:20261023T110000')
        self.assert_deletion()
        self.assertIn(b'EXDATE:20261025T100000\r\n', self.raw)

    def test_tzid_across_dst(self):
        self.raw = self.make('DTSTART;TZID=Europe/Brussels:20261023T100000',
                             'DTEND;TZID=Europe/Brussels:20261023T110000')
        self.assert_deletion()
        self.assertIn(b'EXDATE;TZID=Europe/Brussels:20261025T100000', self.raw)

    def detached(self, excluded=False):
        self.raw = self.make(extra='EXDATE:20261025T100000Z\r\n' if excluded else '')
        detached = (b'BEGIN:VEVENT\r\nUID:synthetic-event\r\n'
                    b'RECURRENCE-ID:20261025T100000Z\r\nDTSTART:20261115T150000Z\r\n'
                    b'DTEND:20261115T160000Z\r\nSUMMARY:Moved far away\r\nEND:VEVENT\r\n')
        self.raw = self.raw.replace(b'END:VCALENDAR', detached + b'END:VCALENDAR')
        return detached

    def test_moved_original_identity(self):
        self.detached()
        rows = self.expanded()[0]
        self.assert_deletion(next(i for i, c in enumerate(rows) if str(c.get('SUMMARY')) == 'Moved far away'))
        self.assertNotIn(b'Moved far away', self.raw)
        self.assertIn(b'EXDATE:20261025T100000Z', self.raw)

    def test_detached_existing_exdate_is_not_duplicated(self):
        self.detached(True)
        rows = self.expanded()[0]
        self.assert_deletion(next(i for i, c in enumerate(rows) if str(c.get('SUMMARY')) == 'Moved far away'))
        self.assertEqual(self.raw.count(b'EXDATE:20261025T100000Z'), 1)

    def test_412_conflict_one_put_no_retry(self):
        token = self.handle(self.expanded()[0][2])
        self.status = 412
        with self.assertRaisesRegex(CalendarError, 'changed since'):
            self.f.p.delete_event(token)
        self.assertEqual(len(self.puts), 1)
        self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])

    def test_missing_unusable_etag(self):
        token = self.handle(self.expanded()[0][2])
        for etag in (None, '', '*', 'W/"weak"', 'unquoted', '"bad\nheader"'):
            with self.subTest(etag=etag):
                self.etag = etag
                self.assert_rejected(token, 'ETag')

    def test_redirect_rejection(self):
        for status in (301, 302, 303, 307, 308):
            self.f.calls.clear()
            self.puts.clear()
            self.status = status
            with self.subTest(status=status), self.assertRaisesRegex(CalendarError, 'not confirmed'):
                self.f.p.delete_event(self.handle(self.expanded()[0][2]))
            self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])
            self.assertEqual(len(self.puts), 1)

    def test_ambiguous_timeout_before_after_one_put_no_retry(self):
        for phase in ('before', 'after'):
            self.raw = self.make()
            self.f.calls.clear()
            self.puts.clear()
            self.timeout = phase
            with self.subTest(phase=phase), self.assertRaisesRegex(CalendarError, 'ambiguous.*no automatic retry') as error:
                self.f.p.delete_event(self.handle(self.expanded()[0][2]))
            self.assertNotIn('fabricated', str(error.exception))
            self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])
            self.assertEqual(len(self.puts), 1)

    def test_ambiguous_accepted_status_one_put(self):
        self.status = 202
        with self.assertRaisesRegex(CalendarError, 'ambiguous.*no automatic retry'):
            self.f.p.delete_event(self.handle(self.expanded()[0][2]))
        self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])
        self.assertEqual(len(self.puts), 1)

    def test_success_200(self):
        self.status = 200
        self.assert_deletion()

    def test_second_delete_stale_id_no_write(self):
        token = self.assert_deletion()
        self.puts.clear()
        self.f.calls.clear()
        self.assert_rejected(token)

    def test_stale_current_definition(self):
        token = self.handle(self.expanded()[0][2])
        for raw in (self.make(rule='RRULE:FREQ=DAILY;COUNT=2\r\n'),
                    self.make(extra='EXDATE:20261025T100000Z\r\n'),
                    self.make('DTSTART:20261023T120000Z', 'DTEND:20261023T130000Z')):
            self.raw = raw
            self.assert_rejected(token)

    def test_tampered_id_no_network(self):
        token = self.handle(self.expanded()[0][2])
        wire = bytearray(base64.urlsafe_b64decode(token[4:] + '=' * (-len(token[4:]) % 4)))
        wire[-1] ^= 1
        self.assert_rejected('ce2.' + base64.urlsafe_b64encode(wire).decode().rstrip('='), 'Invalid event_id')
        self.assertEqual(self.f.calls, [])

    def test_thisandfuture_rejected(self):
        self.detached()
        token = self.handle(self.expanded()[0][0])
        self.raw = self.raw.replace(b'RECURRENCE-ID:', b'RECURRENCE-ID;RANGE=THISANDFUTURE:')
        self.assert_rejected(token)

    def test_missing_duplicate_master_and_duplicate_exceptions(self):
        token = self.handle(self.expanded()[0][2])
        original = self.raw
        body = original[original.index(b'BEGIN:VEVENT'):original.index(b'END:VEVENT') + len(b'END:VEVENT\r\n')]
        self.raw = original.replace(body, b'')
        self.assert_rejected(token)
        self.raw = original.replace(b'END:VCALENDAR', body + b'END:VCALENDAR')
        self.assert_rejected(token)
        detached = self.detached()
        self.raw = self.raw.replace(b'END:VCALENDAR', detached + b'END:VCALENDAR')
        self.assert_rejected(token)

    def test_detached_no_longer_in_rule_rejected(self):
        self.detached()
        token = self.handle(next(c for c in self.expanded()[0] if str(c.get('SUMMARY')) == 'Moved far away'))
        self.raw = self.raw.replace(b'COUNT=5', b'COUNT=2')
        self.assert_rejected(token)

    def test_unresolved_tzid_rejected(self):
        token = self.handle(self.expanded()[0][2])
        self.raw = self.make('DTSTART;TZID=Unknown/Zone:20261023T100000',
                             'DTEND;TZID=Unknown/Zone:20261023T110000')
        self.assert_rejected(token)

    def test_unresolved_tzid_with_utc_suffix_is_not_silently_ignored(self):
        token = self.handle(self.expanded()[0][2])
        self.raw = self.make('DTSTART;TZID=Unknown/Zone:20261023T100000Z',
                             'DTEND;TZID=Unknown/Zone:20261023T110000Z')
        self.assert_rejected(token)

    def test_unsupported_representations_rejected(self):
        token = self.handle(self.expanded()[0][2])
        for extra in ('EXRULE:FREQ=DAILY;COUNT=1\r\n',
                      'RDATE;VALUE=PERIOD:20261025T100000Z/20261025T110000Z\r\n'):
            self.raw = self.make(extra=extra)
            self.assert_rejected(token)
        for rule in ('RRULE:FREQ=HOURLY;COUNT=5\r\n',
                     'RRULE:FREQ=DAILY;COUNT=5;RSCALE=GREGORIAN\r\n',
                     'RRULE:FREQ=DAILY;COUNT=5;COUNT=6\r\n',
                     'RRULE:FREQ=DAILY;COUNT=5\r\nRRULE:FREQ=WEEKLY;COUNT=5\r\n'):
            self.raw = self.make(rule=rule)
            self.assert_rejected(token)

    def test_folded_rule_preserved(self):
        self.raw = self.make(rule='RRULE:FREQ=DAILY;\r\n COUNT=5\r\n')
        before = self.raw
        self.assert_deletion()
        self.assertEqual(self.raw.replace(b'EXDATE:20261025T100000Z\r\n', b''), before)

    def test_dst_fold_selected_is_rejected(self):
        self.raw = self.make('DTSTART;TZID=Europe/Brussels:20261023T023000',
                             'DTEND;TZID=Europe/Brussels:20261023T033000')
        self.assert_rejected(self.handle(self.expanded()[0][2]))

    def test_unrelated_detached_exception_preserved(self):
        detached = self.detached()
        before = self.raw
        self.assert_deletion(0)
        self.assertIn(detached, self.raw)
        self.assertEqual(self.raw.replace(b'EXDATE:20261023T100000Z\r\n', b''), before)

    def test_preserves_unknown_properties_alarms_zones_other_events_byte_for_byte(self):
        other = (b'BEGIN:VEVENT\r\nUID:other\r\nDTSTART:20261101T100000Z\r\n'
                 b'DTEND:20261101T110000Z\r\nX-UNKNOWN;X-PARAM="one,two":opaque\r\nEND:VEVENT\r\n')
        zone = (b'BEGIN:VTIMEZONE\r\nTZID:Custom/Fixed\r\nBEGIN:STANDARD\r\n'
                b'DTSTART:19700101T000000\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0100\r\n'
                b'END:STANDARD\r\nEND:VTIMEZONE\r\n')
        extra = ('X-OPAQUE;X-ARG="one:two":original\\,text\r\n continuation\r\n'
                 'BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT10M\r\n'
                 'DESCRIPTION:Alarm\r\nX-ALARM:unknown\r\nEND:VALARM\r\n')
        self.raw = self.make(extra=extra).replace(b'END:VCALENDAR', other + zone + b'END:VCALENDAR')
        before = self.raw
        self.assert_deletion(2)
        self.assertEqual(self.raw.replace(b'EXDATE:20261025T100000Z\r\n', b''), before)

    def test_malformed_wire_fails_closed(self):
        token = self.handle(self.expanded()[0][2])
        self.raw = self.raw.replace(b'SUMMARY:', b'NO-COLON\r\nSUMMARY:')
        self.assert_rejected(token)

    def test_standalone_uses_original_delete_path(self):
        self.raw = self.make(rule='')
        row = Calendar.from_ical(self.raw).walk('VEVENT')[0]
        token = self.handle(row)
        self.assertEqual(self.f.p.delete_event(token), {'deleted': True, 'event_id': token})
        self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'DELETE'])
        self.assertEqual(self.puts, [])

    def test_master_handle_never_deletes_series(self):
        token = self.handle(Calendar.from_ical(self.raw).walk('VEVENT')[0])
        self.assert_rejected(token, 'Deleting recurring events')

    def test_public_list_id_resolves_original_occurrence(self):
        self.detached()
        rows = self.f.p.list_events('2026-11-15T00:00:00Z', '2026-11-16T00:00:00Z').events
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.f.p.event_ids.decode(rows[0].event_id)['o']['value'], '2026-10-25T10:00:00+00:00')
        self.f.calls.clear()
        self.f.p.delete_event(rows[0].event_id)
        self.assertEqual([m for m, _, _ in self.f.calls], ['GET', 'PUT'])
        self.assertIn(b'EXDATE:20261025T100000Z', self.raw)
