"""Synthetic timing constructs only; no actual iCloud events or credentials."""
from datetime import date
import hashlib
from unittest import TestCase
from unittest.mock import patch
from icalendar import Calendar, Timezone
from hevy_mcp.providers.calendar import provider, diagnostics
from hevy_mcp.providers.calendar.config import CalendarError
from hevy_mcp.providers.calendar.models import CalendarInfo
from tests.test_calendar import event, calendar_env

ERROR = 'CalDAV returned an explicit unresolved timezone; timing cannot be inferred safely.'
INFO = CalendarInfo(id='a' * 64, name='Synthetic calendar')


class DiagnosticTests(TestCase):
    def test_live_floating_construct_is_accepted_at_wire_without_context(self):
        resource = event('DTSTART:20260928T180000', 'DTEND:20260928T181500')
        response = provider.niquests.Response()
        response.status_code = 200
        response._content = resource.data.encode()
        response.headers['Content-Type'] = 'text/calendar'
        with patch.object(provider, 'emit_timezone_diagnostic') as emit:
            provider.validate_response(response, INFO)
            emit.assert_not_called()

    def test_wire_failure_logs_only_approved_fields_and_preserves_error(self):
        resource = event('DTSTART;TZID=Synthetic/Unresolved:20260927T120000', 'DTEND;TZID=Synthetic/Unresolved:20260927T130000',
                         'RECURRENCE-ID:20260927T120000\r\nATTENDEE:mailto:private@example.invalid\r\nURL:https://private.invalid/\r\n')
        response = provider.niquests.Response()
        response.status_code = 200
        response._content = resource.data.encode()
        response.headers['Content-Type'] = 'text/calendar'
        with self.assertLogs(diagnostics.LOG, level='WARNING') as logs, self.assertRaises(CalendarError) as error:
            provider.validate_response(response, INFO)
        self.assertEqual(str(error.exception), ERROR)
        text = '\n'.join(logs.output)
        self.assertIn('Synthetic calendar', text)
        self.assertIn(hashlib.sha256(b'synthetic-event').hexdigest(), text)
        self.assertIn('20260927T120000', text)
        self.assertIn('"stage": "wire"', text)
        self.assertIn('"value_source": "received"', text)
        for forbidden in ('synthetic-event', 'Synthetic appointment', 'Synthetic room', 'Synthetic note',
                          'private@example.invalid', 'https://private.invalid', 'BEGIN:VCALENDAR', 'ATTENDEE'):
            self.assertNotIn(forbidden, text)

    def test_unknown_tzid_is_rejected_before_expansion(self):
        resource = event('DTSTART;TZID=Synthetic/Unresolved:20260927T120000',
                         'DTEND;TZID=Synthetic/Unresolved:20260927T130000')
        with self.assertLogs(diagnostics.LOG, level='WARNING') as logs, self.assertRaises(CalendarError):
            list(provider.normalized_events(resource, INFO))
        self.assertIn('Synthetic/Unresolved', '\n'.join(logs.output))
        self.assertIn('"stage": "wire"', '\n'.join(logs.output))
        self.assertIn('"matching_vtimezone": false', '\n'.join(logs.output))

    def test_supplied_vtimezone_before_and_after_event_is_resolved(self):
        for after in (False, True):
            tzid = 'Synthetic/Explicit-' + str(after)
            zone = Timezone.from_tzid('Europe/Brussels', first_date=date(2025,1,1), last_date=date(2027,1,1))
            zone['TZID'] = tzid
            resource = event('DTSTART;TZID='+tzid+':20260927T120000', 'DTEND;TZID='+tzid+':20260927T130000')
            encoded = zone.to_ical().decode() + '\r\n'
            resource.data = resource.data.replace('END:VCALENDAR', encoded+'END:VCALENDAR') if after else resource.data.replace('BEGIN:VEVENT', encoded+'BEGIN:VEVENT')
            with patch.object(provider, 'emit_timezone_diagnostic') as emit:
                rows = list(provider.normalized_events(resource, INFO))
            self.assertEqual(rows[0][1].start.hour, 10)
            emit.assert_not_called()

    def test_vtimezone_present_but_missing_end_tzid_does_not_supply_a_fallback(self):
        zone = Timezone.from_tzid('Europe/Brussels', first_date=date(2025,1,1), last_date=date(2027,1,1))
        zone['TZID'] = 'Synthetic/Explicit-Partial'
        resource = event('DTSTART;TZID=Synthetic/Explicit-Partial:20260927T120000','DTEND:20260927T130000')
        resource.data = resource.data.replace('BEGIN:VEVENT', zone.to_ical().decode()+'\r\nBEGIN:VEVENT')
        with self.assertRaisesRegex(CalendarError, 'semantics do not match'):
            list(provider.normalized_events(resource, INFO))

    def test_x_wr_timezone_does_not_change_floating_semantics(self):
        resource = event('DTSTART:20260927T120000','DTEND:20260927T130000')
        resource.data = resource.data.replace('BEGIN:VEVENT','X-WR-TIMEZONE:Europe/Brussels\r\nBEGIN:VEVENT')
        row = list(provider.normalized_events(resource, INFO))[0][1]
        self.assertTrue(row.floating)
        self.assertIsNone(row.start.tzinfo)
        self.assertEqual(row.start.hour, 12)

    def test_credentials_in_allowed_metadata_redacted(self):
        env = calendar_env()
        secret = env['CALDAV_PASSWORD']
        resource = event('DTSTART;TZID='+secret+':20260927T120000','DTEND:20260927T130000')
        resource.data = resource.data.replace('BEGIN:VEVENT','X-WR-TIMEZONE:'+env['CALDAV_USERNAME']+'\r\nBEGIN:VEVENT')
        cal = Calendar.from_ical(resource.data)
        with self.assertLogs(diagnostics.LOG, level='WARNING') as logs:
            diagnostics.emit(cal.walk('VEVENT')[0],cal,INFO.id,env['CALDAV_USERNAME'],secrets=(env['CALDAV_USERNAME'],secret))
        text = '\n'.join(logs.output)
        self.assertNotIn(secret,text)
        self.assertNotIn(env['CALDAV_USERNAME'],text)
        self.assertIn('[redacted]',text)

    def test_no_diagnostics_on_success_or_other_failure_and_diagnostic_failure_safe(self):
        with patch.object(provider, 'emit_timezone_diagnostic') as emit:
            list(provider.normalized_events(event(), INFO))
            broken = event().data.replace('UID:synthetic-event\r\n','')
            resource = event(); resource.data = broken
            with self.assertRaises(CalendarError):list(provider.normalized_events(resource, INFO))
            emit.assert_not_called()
        with patch.object(provider, 'emit_timezone_diagnostic', side_effect=RuntimeError('untrusted diagnostic detail')):
            with self.assertRaises(CalendarError) as error:
                list(provider.normalized_events(event('DTSTART;TZID=Synthetic/Unresolved:20260927T120000','DTEND;TZID=Synthetic/Unresolved:20260927T130000'),INFO))
        self.assertEqual(str(error.exception),ERROR)
