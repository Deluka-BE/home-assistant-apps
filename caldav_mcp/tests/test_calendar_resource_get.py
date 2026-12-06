"""Resource handles/read-back against fabricated HTTP; no real account access."""
import base64
from dataclasses import replace
import io
import json
import logging
from unittest import TestCase
from unittest.mock import patch

import caldav
from icalendar import Calendar
from pydantic import SecretStr

from hevy_mcp.providers.calendar import provider
from hevy_mcp.providers.calendar.config import CalendarError
from hevy_mcp.providers.calendar.event_ids import AAD, EventIDs, destination, relative
from tests import test_calendar_create, test_calendar


class ResourceGetTests(TestCase):
    def setUp(self):
        self.f = test_calendar_create.CreateTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.row = self.f.create()
        self.handle = self.f.p.event_ids.decode(self.row.event_id)
        self.target = self.f.calls[-1][1]
        self.f.calls.clear()

    def get(self):
        return self.f.p.get_event(self.row.event_id)

    def forged(self, **fields):
        # Test with a valid MAC but an invalid schema/locator, independently of
        # cryptographic rejection. Never expose this helper to a client.
        raw = json.dumps({**self.handle, **fields}).encode()
        encrypted = self.f.p.event_ids.cipher.encrypt(raw, AAD)
        return 'ce2.' + base64.urlsafe_b64encode(encrypted).decode().rstrip('=')

    def test_single_get_no_report_no_uid_lookup_no_load_or_search(self):
        with patch.object(caldav.Calendar, 'event_by_uid', side_effect=AssertionError('UID lookup')), \
             patch.object(caldav.Calendar, 'search', side_effect=AssertionError('search')), \
             patch.object(caldav.Event, 'load', side_effect=AssertionError('load')):
            self.assertEqual(self.get(), self.row)
        self.assertEqual([(m,u) for m,u,_ in self.f.calls], [('GET', self.target)])

    def test_list_uses_real_resource_without_extra_get_and_is_deterministic(self):
        rows = self.f.p.list_events('2026-09-29T00:00:00+02:00', '2026-09-30T00:00:00+02:00').events
        self.assertEqual(rows, [self.row])
        self.assertEqual([m for m,_,_ in self.f.calls], ['REPORT'])
        self.assertNotIn('icloud', self.row.event_id)
        self.assertNotIn(self.row.uid, self.row.event_id)
        self.assertEqual(self.handle['r'], self.target.rsplit('/',1)[-1])

    def test_restart_same_config_retains_id_and_credentials_rotation_rejects(self):
        codec = EventIDs(self.f.cfg)
        self.assertEqual(codec.decode(self.row.event_id), self.handle)
        self.assertEqual(codec.encode(self.handle['c'],self.handle['r'],self.handle['u'],None), self.row.event_id)
        for changed in (replace(self.f.cfg, username='other@example.invalid'),
                        replace(self.f.cfg, password=SecretStr('bbbb-bbbb-bbbb-bbbb'))):
            with self.assertRaises(CalendarError):
                EventIDs(changed).decode(self.row.event_id)

    def test_ciphertext_is_not_plain_base64_href_or_uid(self):
        encoded = self.row.event_id[4:]
        ciphertext = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded)%4))
        for value in (self.target, self.handle['r'], self.row.uid, self.f.cfg.username, self.f.cfg.password.get_secret_value()):
            self.assertNotIn(value.encode(), ciphertext)

    def test_wrong_key_error_is_fixed_safe_and_precedes_all_network(self):
        output=io.StringIO();handler=logging.StreamHandler(output)
        logging.getLogger().addHandler(handler);self.addCleanup(logging.getLogger().removeHandler,handler)
        for changed in (replace(self.f.cfg,username='other@example.invalid'),
                        replace(self.f.cfg,password=SecretStr('bbbb-bbbb-bbbb-bbbb'))):
            fresh=provider.CalendarProvider(changed)
            with self.subTest(changed_username=changed.username != self.f.cfg.username), \
                 patch.object(fresh,'client_factory') as factory, \
                 patch.object(fresh,'discover') as discovery, \
                 patch.object(provider.niquests.Session,'request') as send:
                with self.assertRaises(CalendarError) as error:
                    fresh.get_event(self.row.event_id)
                self.assertEqual(str(error.exception),
                                 'Invalid event_id; obtain a new ID using calendar_list_events.')
                self.assertIsNone(error.exception.__cause__)
                factory.assert_not_called();discovery.assert_not_called();send.assert_not_called()
                for value in (self.row.event_id,self.handle['r'],self.row.uid,changed.username,
                              changed.password.get_secret_value(), 'InvalidTag'):
                    self.assertNotIn(value,str(error.exception)+output.getvalue())

    def test_locator_ssrf_traversal_matrix_rejected_before_discovery(self):
        for bad in ('http://attacker.invalid/a','https://attacker.invalid/a','//host/path',
                    '../a','..','%2e%2e%2fa','%252e%252e','a%2Fb','a%5cb','a\\b',
                    'a?secret','a#secret','a\x00','a\n','', 'a'*1025, '/absolute', 'a/b'):
            with self.subTest(locator=repr(bad)):
                with patch.object(self.f.p, 'discover') as discovery:
                    with self.assertRaises(CalendarError):
                        self.f.p.get_event(self.forged(r=bad))
                    discovery.assert_not_called()
        self.assertEqual(self.f.calls, [])

    def test_bad_schema_and_versions_rejected_before_discovery(self):
        for fields in ({'v':3},{'v':True},{'extra':'value'},{'c':'bad'},{'c':None},
                       {'u':''},{'u':'a\n'},{'o':{'kind':'unknown','value':'2026-09-27'}},
                       {'o':{'kind':'floating','value':'2026-09-27T10:00:00+00:00'}},
                       {'o':{'kind':'absolute','value':'2026-09-27T10:00:00'}},
                       {'o':{'kind':'date','value':'2026-09-27','extra':1}}):
            with self.subTest(fields=fields), patch.object(self.f.p, 'discover') as discovery:
                with self.assertRaises(CalendarError):self.f.p.get_event(self.forged(**fields))
                discovery.assert_not_called()
        encoded = self.row.event_id[4:]
        tampered = bytearray(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        tampered[-1] ^= 1  # Always change a bit; replacing a character with A can be a no-op.
        tampered_id = 'ce2.' + base64.urlsafe_b64encode(tampered).decode().rstrip('=')
        for value in ('ce3.'+encoded, 'ce2.', 'ce2.invalid', 'x'*4097, tampered_id):
            with self.subTest(value=value[:10]), patch.object(self.f.p, 'discover') as discovery:
                with self.assertRaises(CalendarError):self.f.p.get_event(value)
                discovery.assert_not_called()

    def test_resource_calendar_tampering_and_unknown_calendar_send_no_get(self):
        # Alter ciphertext: cannot rewrite calendar/resource pairing.
        for field in ('c','r'):
            altered = dict(self.handle)
            altered[field] = 'f'*64 if field=='c' else 'other.ics'
            valid_other = self.forged(**altered)
            # A properly issued alternative differs; editing the original bytes
            # without the key never produces that authenticated handle.
            self.assertNotEqual(valid_other,self.row.event_id)
            encoded = self.row.event_id[4:]
            corrupted = bytearray(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)))
            corrupted[20] ^= 1
            with patch.object(self.f.p, 'discover') as discovery:
                with self.assertRaises(CalendarError):
                    self.f.p.get_event('ce2.'+base64.urlsafe_b64encode(corrupted).decode().rstrip('='))
                discovery.assert_not_called()
        with self.assertRaisesRegex(CalendarError,'Selected calendar'):
            self.f.p.get_event(self.forged(c='f'*64))
        self.assertEqual(self.f.calls,[])

    def test_relative_origin_and_collection_are_strict_with_default_443_equivalence(self):
        base = 'https://caldav.icloud.com/123/calendars/test/'
        self.assertEqual(relative(base.replace('.com/','.com:443/'), base+'a.ics'), 'a.ics')
        for url in (base.replace('/test/','/other/')+'a.ics',
                    base.replace('caldav.icloud.com','evil.icloud.com')+'a.ics',
                    base+'../other/a.ics', base+'a.ics?secret'):
            with self.subTest(url=url), self.assertRaises(CalendarError):relative(base,url)
        self.assertEqual(destination(base,'name%20with%20spaces.ics'),base+'name%20with%20spaces.ics')
        self.assertEqual(destination(base,'name%40example.ics'),base+'name%40example.ics')

    def response_failure(self, status, expected):
        response = provider.niquests.Response()
        response.status_code = status
        response._content = b'private-event-content fabricated-secret'
        response.headers.update({'Location':'https://evil.icloud.com/private-calendar/',
                                 'Content-Type':'text/html', 'Set-Cookie':'fabricated-cookie'})
        with patch.object(provider.niquests.Session,'request',return_value=response) as send:
            with self.assertRaisesRegex(CalendarError,expected) as error:self.get()
        send.assert_called_once()
        self.assertEqual(send.call_args.args,('GET',self.target))
        self.assertFalse(send.call_args.kwargs['allow_redirects'])
        self.assertEqual(getattr(error.exception,'status',None),status)
        self.assertLess(len(str(error.exception)),200)
        for value in ('private-event','fabricated','https://','icloud.com'):
            self.assertNotIn(value,str(error.exception))

    def test_all_3xx_are_rejected_without_followup(self):
        for status in (300,301,302,303,304,305,307,308):
            with self.subTest(status=status):self.response_failure(status,'redirect rejected')

    def test_not_found_gone_auth_rate_limit_server_and_unexpected_status(self):
        for status,text in ((404,'not found'),(410,'not found'),(401,'authentication failed'),
                            (403,'access denied'),(429,'rate limited'),(500,'server failure'),
                            (503,'server failure'),(204,'unexpected HTTP'),(207,'unexpected HTTP'),
                            (400,'unexpected HTTP'),(412,'unexpected HTTP')):
            with self.subTest(status=status):self.response_failure(status,text)

    def test_transport_failures_have_no_followup_and_no_sensitive_text(self):
        for kind in (provider.niquests.exceptions.Timeout,provider.niquests.exceptions.SSLError,TypeError):
            with self.subTest(kind=kind.__name__), patch.object(provider.niquests.Session,'request',side_effect=kind('fabricated-secret https://private/')) as send:
                with self.assertRaises(CalendarError) as error:self.get()
                send.assert_called_once()
                self.assertNotIn('fabricated',str(error.exception))
                self.assertNotIn('https://',str(error.exception))

    def test_success_status_invalid_or_empty_content_rejected_without_fallback(self):
        for body,ct in ((b'', 'text/calendar'),(b'private-event-content','text/calendar'),
                        (b'<html>private</html>','text/html'),(b'x'*(10*1024*1024+1),'text/calendar')):
            response=provider.niquests.Response();response.status_code=200
            response._content=body;response.headers['Content-Type']=ct
            with patch.object(provider.niquests.Session,'request',return_value=response) as send:
                with self.assertRaises(CalendarError):self.get()
                send.assert_called_once()

    def test_resource_scope_is_restored_and_cannot_send_twice(self):
        session=provider.ReadSession();self.addCleanup(session.close)
        response=provider.niquests.Response();response.status_code=200
        response._content=self.f.store[self.target];response.headers['Content-Type']='text/calendar'
        with patch.object(provider.niquests.Session,'request',return_value=response) as send:
            with session.resource_get_scope(self.target):
                session.request('GET',self.target)
                with self.assertRaises(CalendarError):session.request('GET',self.target)
            self.assertIsNone(session._resource_get_target)
            send.assert_called_once()

    def test_scope_rejects_other_method_destination_and_nested_scope(self):
        session=provider.ReadSession();self.addCleanup(session.close)
        with patch.object(provider.niquests.Session,'request') as send:
            with session.resource_get_scope(self.target):
                for method,url in (('REPORT',self.target),('GET',self.target+'other')):
                    with self.assertRaises(CalendarError):session.request(method,url)
                with self.assertRaises(CalendarError):
                    with session.resource_get_scope(self.target):pass
            send.assert_not_called()

    def test_legacy_id_rejected_without_discovery_or_uid_lookup(self):
        legacy=provider.token([self.f.info.id,self.row.uid,None])
        with patch.object(self.f.p,'discover') as discovery:
            with self.assertRaisesRegex(CalendarError,'Legacy.*calendar_list_events'):
                self.f.p.get_event(legacy)
            discovery.assert_not_called()
        self.assertEqual(self.f.calls,[])

    def test_resource_uid_reuse_is_not_accepted(self):
        self.f.store[self.target]=self.f.store[self.target].replace(self.row.uid.encode(),b'other-uid')
        with self.assertRaisesRegex(CalendarError,'not found'):self.get()
        self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def recurring(self,start,end,extra,identity=None):
        resource=test_calendar.event(start,end,extra)
        self.target=str(self.f.calendar.url).replace(':443','')+'series.ics'
        self.f.store={self.target:resource.data.encode()}
        component=Calendar.from_ical(resource.data).walk('VEVENT')[0]
        self.row=self.row.model_copy(update={'event_id':self.f.p.event_ids.encode(self.f.info.id,'series.ics','synthetic-event',identity)})
        self.f.calls.clear()

    def test_recurring_master_requires_instance_selection(self):
        self.recurring('DTSTART:20260927T100000Z','DTEND:20260927T110000Z','RRULE:FREQ=DAILY;COUNT=3\r\n')
        with self.assertRaisesRegex(CalendarError,'Select a recurrence instance'):self.get()
        self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def test_normal_absolute_floating_and_all_day_occurrences(self):
        for start,end,kind,value,query_a,query_b in (
            ('DTSTART:20260927T100000Z','DTEND:20260927T110000Z','absolute','2026-09-28T10:00:00+00:00','2026-09-28T00:00:00Z','2026-09-29T00:00:00Z'),
            ('DTSTART:20260927T100000','DTEND:20260927T110000','floating','2026-09-28T10:00:00','2026-09-28T00:00:00+02:00','2026-09-29T00:00:00+02:00'),
            ('DTSTART;VALUE=DATE:20260927','DTEND;VALUE=DATE:20260928','date','2026-09-28','2026-09-28T00:00:00Z','2026-09-29T00:00:00Z')):
            with self.subTest(kind=kind):
                self.recurring(start,end,'RRULE:FREQ=DAILY;COUNT=3\r\n',{'kind':kind,'value':value})
                listed=self.f.p.list_events(query_a,query_b).events[0]
                self.f.calls.clear()
                self.assertEqual(self.f.p.get_event(listed.event_id),listed)
                self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def test_moved_override_uses_original_identity_even_outside_expansion_window(self):
        self.recurring('DTSTART:20260927T100000Z','DTEND:20260927T110000Z','RRULE:FREQ=DAILY;COUNT=3\r\n',
                       {'kind':'absolute','value':'2026-09-28T10:00:00+00:00'})
        override=test_calendar.event('DTSTART:20261010T120000Z','DTEND:20261010T130000Z','RECURRENCE-ID:20260928T100000Z\r\n')
        c=Calendar.from_ical(self.f.store[self.target]);c.add_component(Calendar.from_ical(override.data).walk('VEVENT')[0]);self.f.store[self.target]=c.to_ical()
        self.assertEqual(self.get().start.day,10)
        self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def test_detached_override_and_changed_event_read_current_content(self):
        self.recurring('DTSTART:20260928T120000','DTEND:20260928T130000',
                       'RECURRENCE-ID:20260928T100000\r\n',
                       {'kind':'floating','value':'2026-09-28T10:00:00'})
        self.assertEqual(self.get().start.hour,12)
        self.f.store[self.target]=self.f.store[self.target].replace(b'Synthetic appointment',b'Updated title')
        self.assertEqual(self.get().title,'Updated title')
        self.assertEqual([m for m,_,_ in self.f.calls],['GET','GET'])

    def test_timezone_recurrence_roundtrip_across_dst(self):
        self.recurring('DTSTART;TZID=Europe/Brussels:20261024T120000',
                       'DTEND;TZID=Europe/Brussels:20261024T130000',
                       'RRULE:FREQ=DAILY;COUNT=3\r\n')
        listed=self.f.p.list_events('2026-10-25T00:00:00+02:00','2026-10-26T00:00:00+01:00').events[0]
        self.assertEqual(listed.start.hour,11)
        self.f.calls.clear()
        self.assertEqual(self.f.p.get_event(listed.event_id),listed)
        self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def test_invalid_discovered_resource_locator_fails_without_get(self):
        from types import SimpleNamespace
        for url in ('https://evil.icloud.com/test.ics',self.target+'/nested.ics',self.target+'?secret'):
            with self.subTest(url=url), patch.object(caldav.Calendar,'search',return_value=[SimpleNamespace(url=url,data=self.f.store[self.target].decode())]):
                with self.assertRaises(CalendarError):
                    self.f.p.list_events('2026-09-29T00:00:00Z','2026-09-30T00:00:00Z')
        self.assertEqual(self.f.calls,[])

    def test_error_restores_scope_before_client_cleanup(self):
        clients=[]
        factory=self.f.p.client_factory
        def capture(settings):
            client=factory(settings);clients.append(client);return client
        self.f.p.client_factory=capture
        self.response_failure(302,'redirect rejected')
        self.assertIsNone(clients[0].session._resource_get_target)

    def test_duplicate_unknown_fields_and_oversized_uid_are_rejected(self):
        for fields in ({'u':'a'*513},{'r':'%ff.ics'},{'r':'%zz.ics'}):
            with self.subTest(fields=fields), self.assertRaises(CalendarError):
                self.f.p.get_event(self.forged(**fields))
        self.assertEqual(self.f.calls,[])

    def test_cancelled_and_exdate_occurrences_are_not_found(self):
        for cancel in (False,True):
            with self.subTest(cancel=cancel):
                self.recurring('DTSTART:20260927T100000Z','DTEND:20260927T110000Z',
                               'RRULE:FREQ=DAILY;COUNT=3\r\n'+('' if cancel else 'EXDATE:20260928T100000Z\r\n'),
                               {'kind':'absolute','value':'2026-09-28T10:00:00+00:00'})
                if cancel:
                    override=test_calendar.event('DTSTART:20260928T100000Z','DTEND:20260928T110000Z',
                                                'RECURRENCE-ID:20260928T100000Z\r\nSTATUS:CANCELLED\r\n')
                    c=Calendar.from_ical(self.f.store[self.target]);c.add_component(Calendar.from_ical(override.data).walk('VEVENT')[0]);self.f.store[self.target]=c.to_ical()
                with self.assertRaisesRegex(CalendarError,'not found'):self.get()
                self.assertEqual([m for m,_,_ in self.f.calls],['GET'])

    def test_error_logs_never_include_sensitive_response_or_exception(self):
        output=io.StringIO();handler=logging.StreamHandler(output)
        logging.getLogger().addHandler(handler);self.addCleanup(logging.getLogger().removeHandler,handler)
        self.response_failure(403,'access denied')
        self.assertNotIn('fabricated',output.getvalue())
        self.assertNotIn('private-calendar',output.getvalue())
