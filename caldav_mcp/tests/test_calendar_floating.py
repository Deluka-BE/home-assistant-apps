"""Floating RFC 5545 values stay wall-clock values, synthetic fixtures only."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch
from icalendar import Calendar
from hevy_mcp.providers.calendar import provider
from hevy_mcp.providers.calendar.config import CalendarError
from tests import test_calendar
from tests.test_calendar import event


class FloatingTests(TestCase):
    def setUp(self):
        test_calendar.CalendarTests.setUp(self)
        self.resource = event('DTSTART:20260928T180000', 'DTEND:20260928T181500')
        self.resource.data = self.resource.data.replace('Synthetic appointment', 'Synthetic blood donation')
        self.calendar.search.return_value = [self.resource]
        self.calendar.event_by_uid.return_value = self.resource

    def query(self, a='2026-09-28T00:00:00+02:00', b='2026-09-29T00:00:00+02:00'):
        return self.p.list_events(a, b)

    def test_exact_live_case_wall_clock_output_and_get_event(self):
        row = self.query().events[0]
        self.assertEqual(row.start, datetime(2026,9,28,18))
        self.assertEqual(row.end, datetime(2026,9,28,18,15))
        self.assertTrue(row.floating)
        self.assertFalse(row.all_day)
        data = row.model_dump(mode='json')
        self.assertEqual(data['start'], '2026-09-28T18:00:00')
        self.assertEqual(data['end'], '2026-09-28T18:15:00')
        self.assertEqual(self.p.get_event(row.event_id), row)
        self.calendar.get_properties.assert_not_called()

    def test_buffered_event_is_excluded_for_previous_day(self):
        self.assertEqual(self.query('2026-09-27T00:00:00+02:00', '2026-09-28T00:00:00+02:00').events, [])

    def test_offsets_are_not_assigned_to_floating_events(self):
        for offset in ('+02:00', '-11:00', '+14:00', 'Z'):
            row = self.query('2026-09-28T17:59:00'+offset, '2026-09-28T18:01:00'+offset).events[0]
            self.assertIsNone(row.start.tzinfo)
            self.assertEqual(row.start.hour, 18)
        self.assertEqual(self.query('2026-09-28T18:15:00+02:00','2026-09-28T19:00:00+02:00').events, [])

    def test_floating_daily_recurrence_exdate_and_roundtrip(self):
        self.resource.data = self.resource.data.replace('END:VEVENT', 'RRULE:FREQ=DAILY;COUNT=3\r\nEXDATE:20260929T180000\r\nEND:VEVENT')
        rows = self.query('2026-09-28T00:00:00+02:00', '2026-10-01T00:00:00+02:00').events
        self.assertEqual([r.start.day for r in rows], [28,30])
        self.assertTrue(all(r.start.hour == 18 and r.start.tzinfo is None and r.floating for r in rows))
        self.assertEqual(len({r.event_id for r in rows}), 2)
        self.assertEqual(self.p.get_event(rows[1].event_id), rows[1])

    def test_floating_rdate_and_override(self):
        self.resource.data = self.resource.data.replace('END:VEVENT', 'RDATE:20260929T180000\r\nEND:VEVENT')
        override = event('DTSTART:20260929T190000','DTEND:20260929T191500','RECURRENCE-ID:20260929T180000\r\n')
        self.resource.data = self.resource.data.replace('END:VCALENDAR', Calendar.from_ical(override.data).walk('VEVENT')[0].to_ical().decode()+'\r\nEND:VCALENDAR')
        rows = self.query('2026-09-28T00:00:00Z', '2026-09-30T00:00:00Z').events
        self.assertEqual([(r.start.day,r.start.hour) for r in rows], [(28,18),(29,19)])
        self.assertEqual(self.p.get_event(rows[1].event_id), rows[1])

    def test_dst_gaps_and_folds_stay_floating(self):
        for start, end in (('20260328T023000','20260328T024500'),('20261024T023000','20261024T024500')):
            resource = event('DTSTART:'+start,'DTEND:'+end,extra='RRULE:FREQ=DAILY;COUNT=3\r\n')
            self.calendar.search.return_value = [resource]
            month = int(start[4:6]); day = int(start[6:8])
            rows = self.query(f'2026-{month:02d}-{day:02d}T00:00:00+01:00',f'2026-{month:02d}-{day+3:02d}T00:00:00+02:00').events
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(r.start.hour == 2 and r.start.minute == 30 and r.start.tzinfo is None for r in rows))

    def test_x_wr_timezone_is_not_used_during_expansion(self):
        self.resource.data = self.resource.data.replace('BEGIN:VEVENT','X-WR-TIMEZONE:Europe/Brussels\r\nBEGIN:VEVENT').replace('END:VEVENT', 'RRULE:FREQ=DAILY;COUNT=2\r\nEND:VEVENT')
        rows = self.query('2026-09-28T00:00:00Z','2026-09-30T00:00:00Z').events
        self.assertEqual(len(rows),2)
        self.assertTrue(all(r.start.hour == 18 and r.start.tzinfo is None for r in rows))

    def test_absolute_utc_and_explicit_tzid_unchanged(self):
        for start,end in (('DTSTART:20260928T160000Z','DTEND:20260928T161500Z'),('DTSTART;TZID=Europe/Brussels:20260928T180000','DTEND;TZID=Europe/Brussels:20260928T181500')):
            self.calendar.search.return_value = [event(start,end,extra='RRULE:FREQ=DAILY;COUNT=2\r\n')]
            rows = self.query('2026-09-28T00:00:00Z','2026-09-30T00:00:00Z').events
            self.assertEqual(len(rows),2)
            self.assertTrue(all(r.start.hour == 16 and r.start.tzinfo == timezone.utc and not r.floating for r in rows))

    def test_unresolved_tzid_rejected_before_expansion(self):
        self.calendar.search.return_value = [event('DTSTART;TZID=Synthetic/Unknown:20260928T180000','DTEND;TZID=Synthetic/Unknown:20260928T181500',extra='RRULE:FREQ=DAILY;COUNT=2\r\n')]
        with patch.object(provider, 'CalendarQuery') as expand, patch.object(provider,'emit_timezone_diagnostic'):
            with self.assertRaisesRegex(CalendarError,'explicit unresolved timezone'): self.query()
            expand.assert_not_called()

    def test_mixed_floating_and_absolute_end_is_rejected(self):
        self.calendar.search.return_value = [event('DTSTART:20260928T180000','DTEND:20260928T181500Z')]
        with self.assertRaisesRegex(CalendarError, 'semantics'): self.query()

    def test_real_library_report_preserves_floating_and_no_server_expand(self):
        from xml.sax.saxutils import escape
        from hevy_mcp.providers.calendar.config import Settings
        from tests.test_calendar import calendar_env
        bodies = []
        def response(method,url,**kwargs):
            body = kwargs.get('data', b'')
            body = body.decode() if isinstance(body,bytes) else str(body)
            if method == 'REPORT':
                bodies.append(body)
                href = '/123/calendars/test/event.ics'
                props = '<c:calendar-data>'+escape(self.resource.data)+'</c:calendar-data>'
            elif 'current-user-principal' in body:
                href = '/'
                props = '<d:current-user-principal><d:href>/123/principal/</d:href></d:current-user-principal>'
            elif 'calendar-home-set' in body:
                href = '/123/principal/'
                props = '<c:calendar-home-set><d:href>/123/calendars/</d:href></c:calendar-home-set>'
            else:
                href = '/123/calendars/test/'
                props = '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>Synthetic</d:displayname>'
            payload = '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>'+href+'</d:href><d:propstat><d:prop>'+props+'</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>'
            result = provider.niquests.Response()
            result.status_code=207; result.reason='Multi-Status'; result.url=str(url)
            result._content=payload.encode(); result.headers['Content-Type']='application/xml'
            return result
        p = provider.CalendarProvider(Settings.from_env(calendar_env()))
        with patch.object(provider.niquests.Session,'request',side_effect=response):
            self.assertEqual(p.list_events('2026-09-27T00:00:00+02:00','2026-09-28T00:00:00+02:00').events, [])
            row = p.list_events('2026-09-28T00:00:00+02:00','2026-09-29T00:00:00+02:00').events[0]
            self.assertEqual(row.start,datetime(2026,9,28,18))
            self.assertTrue(row.floating)
        from lxml import etree
        for body in bodies:
            xml = etree.fromstring(body.encode())
            self.assertFalse(list(xml.iter('{urn:ietf:params:xml:ns:caldav}expand')))
            self.assertTrue(list(xml.iter('{urn:ietf:params:xml:ns:caldav}time-range')))

    def test_cancelled_floating_override_is_not_reintroduced(self):
        self.resource.data = self.resource.data.replace('END:VEVENT','RRULE:FREQ=DAILY;COUNT=3\r\nEND:VEVENT')
        cancelled = event('DTSTART:20260929T180000','DTEND:20260929T181500', 'RECURRENCE-ID:20260929T180000\r\nSTATUS:CANCELLED\r\n')
        self.resource.data = self.resource.data.replace('END:VCALENDAR', Calendar.from_ical(cancelled.data).walk('VEVENT')[0].to_ical().decode()+'\r\nEND:VCALENDAR')
        self.assertEqual([r.start.day for r in self.query('2026-09-28T00:00:00Z','2026-10-01T00:00:00Z').events], [28,30])

    def test_mixed_absolute_and_floating_resources_remain_distinct(self):
        absolute = event('DTSTART:20260928T160000Z','DTEND:20260928T161500Z')
        absolute.data = absolute.data.replace('UID:synthetic-event','UID:synthetic-absolute')
        self.calendar.search.return_value = [self.resource, absolute]
        rows = self.query().events
        self.assertEqual(len(rows),2)
        self.assertEqual({r.floating for r in rows},{False,True})

    def test_mcp_call_returns_offset_free_values(self):
        import asyncio, os
        from mcp.server import MCPServer
        from hevy_mcp.providers.calendar import tools
        from tests.test_calendar import calendar_env
        mcp = MCPServer('floating test')
        with patch.dict(os.environ,calendar_env(),clear=True): tools.register(mcp)
        with patch.object(provider,'configured_provider',return_value=self.p):
            result = asyncio.run(mcp.call_tool('calendar_list_events', {
                'start_datetime':'2026-09-28T00:00:00+02:00', 'end_datetime':'2026-09-29T00:00:00+02:00'}))
        self.assertIn('2026-09-28T18:00:00',str(result))
        self.assertNotIn('2026-09-28T18:00:00Z',str(result))
        self.assertNotIn('2026-09-28T18:00:00+02:00',str(result))
