"""Synthetic iCalendar data only; no real accounts, credentials or network."""
import asyncio
import contextlib
import importlib
import io
import logging
import os
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch, AsyncMock

from icalendar import Calendar
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError
from starlette.testclient import TestClient

from hevy_mcp.providers.calendar.config import Settings, CalendarError
from hevy_mcp.providers.calendar import provider, tools


def calendar_env():
    # Fabricated at runtime, not an Apple credential.
    return {"CALDAV_URL": "https://caldav.icloud.com/", "CALDAV_USERNAME": "synthetic@example.invalid",
            "CALDAV_PASSWORD": '-'.join([chr(97) * 4] * 4), "CALDAV_TIMEOUT": "10"}


def event(start_line='DTSTART:20260927T100000Z', end_line='DTEND:20260927T110000Z', extra=''):
    return SimpleNamespace(url='https://p01-caldav.icloud.com/123/calendars/test/synthetic.ics', data='BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:synthetic-event\r\nSUMMARY:Synthetic appointment\r\nLOCATION:Synthetic room\r\nDESCRIPTION:Synthetic note\r\n'+start_line+'\r\n'+end_line+'\r\n'+extra+'END:VEVENT\r\nEND:VCALENDAR\r\n')


class CalendarTests(TestCase):
    def setUp(self):
        self.calendar = Mock()
        self.calendar.url = 'https://p01-caldav.icloud.com/123/calendars/test/'
        self.calendar.name = 'Synthetic calendar'
        self.calendar.search.return_value = [event()]
        self.calendar.event_by_uid.return_value = event()
        self.client = Mock()
        self.client.session = provider.ReadSession()
        self.addCleanup(self.client.session.close)
        self.client.request.side_effect = lambda *a, **k: SimpleNamespace(status=200, raw=self.calendar.search.return_value[0].data)
        self.client.principal.return_value.calendars.return_value = [self.calendar]
        self.factory = Mock(return_value=self.client)
        self.p = provider.CalendarProvider(Settings.from_env(calendar_env()), self.factory)
        self.cid = provider.calendar_info(self.calendar).id

    def listed(self):
        return self.p.list_events('2026-09-27T00:00:00Z', '2026-09-28T00:00:00Z')

    def test_live_range_is_deliberately_buffered_and_later_event_is_filtered(self):
        self.calendar.search.return_value = [event('DTSTART:20260928T160000Z', 'DTEND:20260928T161500Z')]
        rows = self.p.list_events('2026-09-27T00:00:00+02:00', '2026-09-28T00:00:00+02:00')
        self.calendar.search.assert_called_once_with(
            start=datetime(2026, 9, 25, 22, tzinfo=timezone.utc),
            end=datetime(2026, 9, 28, 22, tzinfo=timezone.utc), event=True, expand=False, post_filter=False)
        self.assertEqual(rows.events, [])

    def test_live_floating_construct_is_excluded_by_overlap_filter(self):
        self.calendar.search.return_value = [event('DTSTART:20260928T180000', 'DTEND:20260928T181500')]
        with patch.object(provider, 'emit_timezone_diagnostic') as emit:
            self.assertEqual(self.p.list_events('2026-09-27T00:00:00+02:00', '2026-09-28T00:00:00+02:00').events, [])
            emit.assert_not_called()

    def test_config_optional_and_repr_redacted(self):
        self.assertIsNone(Settings.from_env({}))
        cfg = Settings.from_env(calendar_env())
        self.assertEqual(cfg.timeout, 10)
        self.assertNotIn(calendar_env()['CALDAV_PASSWORD'], repr(cfg))
        self.assertNotIn(calendar_env()['CALDAV_USERNAME'], repr(cfg))

    def test_invalid_configuration_never_echoes_values(self):
        env = calendar_env()
        for key, value in [('CALDAV_USERNAME',''), ('CALDAV_PASSWORD','normal-account-password'),
                           ('CALDAV_URL','http://caldav.icloud.com'), ('CALDAV_URL','https://attacker.invalid'),
                           ('CALDAV_URL','https://user:password@caldav.icloud.com'),
                           ('CALDAV_TIMEOUT','0'), ('CALDAV_TIMEOUT','61')]:
            with self.subTest(key=key,value=value), self.assertRaises(CalendarError) as raised:
                Settings.from_env({**env,key:value})
            self.assertNotIn(env['CALDAV_PASSWORD'], str(raised.exception))
            if len(value) > 3:
                self.assertNotIn(value, str(raised.exception))

    def test_discovery_stable_opaque_ids_no_urls(self):
        result = self.p.list_calendars()
        self.assertEqual(result.calendars[0].id,self.cid)
        self.assertEqual(len(self.cid),64)
        self.assertNotIn('icloud.com',result.model_dump_json())
        self.client.principal.assert_called_once_with()
        self.client.close.assert_called_once_with()

    def test_parse_timed_event_and_get_by_identifier(self):
        row = self.listed().events[0]
        self.assertEqual(row.start,datetime(2026,9,27,10,tzinfo=timezone.utc))
        self.assertFalse(row.all_day)
        self.assertEqual(row.location,'Synthetic room')
        self.assertEqual(row.description,'Synthetic note')
        self.assertEqual(self.p.get_event(row.event_id),row)
        self.calendar.event_by_uid.assert_not_called()
        self.client.request.assert_called_once_with(self.calendar.search.return_value[0].url, method='GET')

    def test_all_day_exclusive_end_and_default_one_day(self):
        self.calendar.search.return_value=[event('DTSTART;VALUE=DATE:20260927','DTEND;VALUE=DATE:20260929')]
        row=self.listed().events[0]
        self.assertTrue(row.all_day)
        self.assertEqual(row.end,date(2026,9,29))
        self.calendar.search.return_value=[event('DTSTART;VALUE=DATE:20260927','')]
        self.assertEqual(self.listed().events[0].end,date(2026,9,28))

    def test_timezone_dst_conversion(self):
        self.calendar.search.return_value=[event('DTSTART;TZID=Europe/Brussels:20260927T120000','DTEND;TZID=Europe/Brussels:20260927T130000')]
        self.assertEqual(self.listed().events[0].start.hour,10)
        self.calendar.search.return_value=[event('DTSTART;TZID=Europe/Brussels:20261025T120000','DTEND;TZID=Europe/Brussels:20261025T130000')]
        rows=self.p.list_events('2026-10-25T00:00:00Z','2026-10-26T00:00:00Z')
        self.assertEqual(rows.events[0].start.hour,11)

    def test_unknown_timezone_fails_safely(self):
        for suffix in (';TZID=Unknown/Zone',):
            self.calendar.search.return_value=[event(f'DTSTART{suffix}:20260927T100000',f'DTEND{suffix}:20260927T110000')]
            with self.assertRaises(CalendarError):self.listed()

    def test_duration_and_missing_end(self):
        self.calendar.search.return_value=[event(end_line='DURATION:PT30M')]
        self.assertEqual(self.listed().events[0].end.minute,30)
        self.calendar.search.return_value=[event(end_line='')]
        self.assertEqual(self.listed().events[0].start,self.listed().events[0].end)

    def test_empty_and_cancelled_events(self):
        self.calendar.search.return_value=[]
        self.assertEqual(self.listed().events,[])
        self.calendar.search.return_value=[event(extra='STATUS:CANCELLED\r\n')]
        self.assertEqual(self.listed().events,[])

    def test_range_validation_before_connection(self):
        for a,b in [('2026-09-27','2026-09-28'),('2026-09-27T00:00:00','2026-09-28T00:00:00Z'),
                    ('bad','bad'),('2026-09-28T00:00:00Z','2026-09-27T00:00:00Z'),
                    ('2026-01-01T00:00:00Z','2028-01-01T00:00:00Z')]:
            with self.assertRaises(CalendarError):self.p.list_events(a,b)
        self.factory.assert_not_called()

    def test_calendar_selection_and_missing_calendar(self):
        other=Mock(url='https://p01-caldav.icloud.com/123/calendars/other/',name='Other')
        self.client.principal.return_value.calendars.return_value.append(other)
        self.assertEqual(len(self.p.list_events('2026-09-27T00:00:00Z','2026-09-28T00:00:00Z',self.cid).events),1)
        other.search.assert_not_called()
        with self.assertRaisesRegex(CalendarError,'not found'):self.p.list_events('2026-09-27T00:00:00Z','2026-09-28T00:00:00Z','missing')

    def test_overlap_filter_and_boundary(self):
        self.calendar.search.return_value=[event('DTSTART:20260926T230000Z','DTEND:20260927T010000Z')]
        self.assertEqual(len(self.listed().events),1)
        self.calendar.search.return_value=[event('DTSTART:20260926T230000Z','DTEND:20260927T000000Z')]
        self.assertEqual(self.listed().events,[])

    def test_recurrence_instance_identifier_roundtrip(self):
        resource=event(extra='RECURRENCE-ID:20260927T100000Z\r\n')
        self.calendar.search.return_value=[resource]
        row=self.listed().events[0]
        self.assertEqual(self.p.get_event(row.event_id),row)
        self.assertFalse(self.calendar.search.call_args.kwargs['expand'])
        self.assertNotIn('uid', self.calendar.search.call_args.kwargs)
        self.calendar.search.assert_called_once()

    def test_invalid_identifier_and_response(self):
        with self.assertRaisesRegex(CalendarError,'Invalid event_id'):self.p.get_event('https://attacker.invalid')
        self.calendar.search.return_value=[SimpleNamespace(data='invalid private response')]
        with self.assertRaises(CalendarError) as raised:self.listed()
        self.assertNotIn('private response',str(raised.exception))

    def test_event_not_found_and_redirect_to_trusted_icloud_host(self):
        row=self.listed().events[0]
        self.client.request.side_effect=provider.ResourceGetError(404)
        with self.assertRaisesRegex(CalendarError,'not found') as raised:self.p.get_event(row.event_id)
        self.assertNotIn('upstream detail',str(raised.exception))
        redirect=Mock(status_code=307,headers={'Location':'https://p01-caldav.icloud.com/principal/'})
        final=provider.niquests.Response()
        final.status_code=207
        final._content=b'<d:multistatus xmlns:d="DAV:"/>'
        final.headers['Content-Type']='application/xml'
        session=provider.ReadSession()
        with patch.object(provider.niquests.Session,'request',side_effect=[redirect,final]) as request:
            self.assertIs(session.request('PROPFIND','https://caldav.icloud.com/'),final)
            self.assertEqual(request.call_args.args,('PROPFIND','https://p01-caldav.icloud.com/principal/'))
        session.close()

    def test_auth_timeout_connection_errors_sanitized(self):
        secret=calendar_env()['CALDAV_PASSWORD']
        for error in [provider.daverror.AuthorizationError(reason=secret),TimeoutError(secret),
                      provider.niquests.exceptions.Timeout(secret),provider.niquests.exceptions.ConnectionError(secret),
                      ValueError(secret)]:
            self.factory.side_effect=error
            with self.assertRaises(CalendarError) as raised:self.p.list_calendars()
            self.assertNotIn(secret,str(raised.exception))

    def test_transport_rejects_writes_and_external_redirects(self):
        session=provider.ReadSession()
        for method in ('POST','PUT','DELETE','PROPPATCH','MKCALENDAR'):
            with patch.object(provider.niquests.Session,'request') as request:
                with self.assertRaises(CalendarError):session.request(method,'https://caldav.icloud.com/')
                request.assert_not_called()
        response=Mock(status_code=302,headers={'Location':'https://attacker.invalid/'})
        with patch.object(provider.niquests.Session,'request',return_value=response) as request:
            with self.assertRaises(CalendarError):session.request('PROPFIND','https://caldav.icloud.com/')
            self.assertEqual(request.call_count,1)
            self.assertFalse(request.call_args.kwargs['allow_redirects'])
        session.close()

    def test_client_tls_timeout_no_ambient_secrets(self):
        cfg=Settings.from_env(calendar_env())
        client=provider.open_client(cfg)
        self.assertFalse(client.session.trust_env)
        self.assertEqual(client.timeout,10)
        self.assertTrue(client.ssl_verify_cert)
        self.assertIsInstance(client.session,provider.ReadSession)
        client.close()

    def test_debug_output_cannot_expose_library_payload(self):
        stream=io.StringIO()
        handler=logging.StreamHandler(stream)
        logger=logging.getLogger('caldav')
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler,handler)
        provider.quiet_dependencies()
        logger.error(calendar_env()['CALDAV_PASSWORD'])
        self.assertEqual(stream.getvalue(),'')
        self.assertFalse(provider.daverror.debug_dump_communication)

    def test_root_library_diagnostics_filtered_without_hiding_other_logs(self):
        stream=io.StringIO()
        handler=logging.StreamHandler(stream)
        root=logging.getLogger()
        root.addHandler(handler)
        self.addCleanup(root.removeHandler,handler)
        provider.quiet_dependencies()
        record=logging.LogRecord('root',logging.ERROR,'/packages/caldav/davclient.py',1,calendar_env()['CALDAV_PASSWORD'],(),None)
        handler.handle(record)
        handler.handle(logging.LogRecord('root',logging.ERROR,'/hevy_mcp/client.py',1,'safe unrelated log',(),None))
        self.assertEqual(stream.getvalue(),'safe unrelated log\n')

    def test_invalid_response_rejected_before_library_logging(self):
        for content,ctype in [(b'<broken secret','text/xml'),(b'<html>untrusted</html>','text/html'),
                              (b'<!DOCTYPE foo><foo/>','application/xml')]:
            response=provider.niquests.Response()
            response.status_code=200
            response._content=content
            response.headers['Content-Type']=ctype
            with self.assertRaises(CalendarError):provider.validate_response(response)

    def test_real_library_discovery_and_report_with_mock_http(self):
        from xml.sax.saxutils import escape
        def multistatus(href,props):
            return ('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>'+href+'</d:href><d:propstat><d:prop>'+props+'</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>').encode()
        methods=[]
        def response(method,url,**kwargs):
            methods.append(method)
            if method == 'GET':
                result=provider.niquests.Response()
                result.status_code=200
                result._content=getattr(self,'wire_event',event()).data.encode()
                result.headers['Content-Type']='text/calendar'
                return result
            body=str(kwargs.get('data',''))
            if method=='REPORT':
                props='<c:calendar-data>'+escape(getattr(self,'wire_event',event()).data)+'</c:calendar-data>'
                payload=multistatus('/123/calendars/test/event.ics',props)
            elif 'current-user-principal' in body:
                payload=multistatus('/', '<d:current-user-principal><d:href>/123/principal/</d:href></d:current-user-principal>')
            elif 'calendar-home-set' in body:
                payload=multistatus('/123/principal/','<c:calendar-home-set><d:href>/123/calendars/</d:href></c:calendar-home-set>')
            else:
                payload=multistatus('/123/calendars/test/','<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>Synthetic calendar</d:displayname>')
            result=provider.niquests.Response()
            result.status_code=207
            result.reason='Multi-Status'
            result.url=str(url)
            result._content=payload
            result.headers['Content-Type']='application/xml'
            return result
        p=provider.CalendarProvider(Settings.from_env(calendar_env()))
        with patch.object(provider.niquests.Session,'request',side_effect=response):
            self.assertEqual(len(p.list_calendars().calendars),1)
            rows=p.list_events('2026-09-27T00:00:00Z','2026-09-28T00:00:00Z')
            self.assertEqual(len(rows.events),1)
            self.assertEqual(p.get_event(rows.events[0].event_id).uid,'synthetic-event')
            self.wire_event=event(extra='RRULE:FREQ=DAILY;COUNT=3\r\nEXDATE:20260928T100000Z\r\n')
            recurring=p.list_events('2026-09-27T00:00:00Z','2026-09-30T00:00:00Z')
            self.assertEqual([r.start.day for r in recurring.events],[27,29])
            self.assertEqual(len({r.event_id for r in recurring.events}),2)
            self.assertEqual(p.get_event(recurring.events[1].event_id),recurring.events[1])
        self.assertEqual(set(methods),{'PROPFIND','REPORT','GET'})


    def test_event_count_limit_not_silent_truncation(self):
        self.calendar.search.return_value=[event(),event()]
        with patch.object(provider,'MAX_EVENTS',1):
            with self.assertRaisesRegex(CalendarError,'Too many'):self.listed()

    def test_mutation_transport_is_exact_and_etag_guarded(self):
        target = "https://p01-caldav.icloud.com/123/calendars/test/synthetic.ics"
        payload = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
        session = provider.ReadSession()
        self.addCleanup(session.close)

        put_response = SimpleNamespace(status_code=204, headers={}, _content=b"", close=Mock())
        with patch.object(provider.niquests.Session, "request", return_value=put_response) as upstream:
            with session.mutation_scope("PUT", target, '"etag-1"', payload):
                result = session.put(
                    target,
                    data=payload,
                    headers={"If-Match": '"etag-1"', "Content-Type": "text/calendar; charset=utf-8"},
                )
            self.assertEqual(result.status_code, 204)
            self.assertEqual(upstream.call_args.args[0], "PUT")
            self.assertEqual(upstream.call_args.args[1], target)

        delete_response = SimpleNamespace(status_code=204, headers={}, _content=b"", close=Mock())
        with patch.object(provider.niquests.Session, "request", return_value=delete_response) as upstream:
            with session.mutation_scope("DELETE", target, '"etag-2"'):
                result = session.delete(target, headers={"If-Match": '"etag-2"'})
            self.assertEqual(result.status_code, 204)
            self.assertEqual(upstream.call_args.args[0], "DELETE")

        with self.assertRaises(CalendarError):
            with session.mutation_scope("PUT", target, '"etag-3"', payload):
                session.put(
                    target,
                    data=payload + b"x",
                    headers={"If-Match": '"etag-3"', "Content-Type": "text/calendar; charset=utf-8"},
                )



    def test_conditional_registration_readonly_and_safe_mcp_errors(self):
        for env,count in [({},0),(calendar_env(),7)]:
            registry=MCPServer('calendar test')
            with patch.dict(os.environ,env,clear=True):tools.register(registry)
            registered=asyncio.run(registry.list_tools())
            self.assertEqual(len(registered),count)
            expected = {"calendar_list_calendars", "calendar_list_events", "calendar_get_event",
                        "calendar_get_timezone_diagnostic", "calendar_create_event",
                        "calendar_update_event", "calendar_delete_event"} if count else set()
            self.assertEqual({row.name for row in registered}, expected)
            for row in registered:
                self.assertEqual(row.annotations.read_only_hint, row.name not in {
                    "calendar_create_event", "calendar_update_event", "calendar_delete_event"
                })
                self.assertEqual(row.annotations.destructive_hint, row.name in {
                    "calendar_update_event", "calendar_delete_event"
                })
                self.assertNotIn('password',str(row.input_schema))
        with patch.object(provider,'configured_provider',side_effect=RuntimeError(calendar_env()['CALDAV_PASSWORD'])):
            with self.assertRaises(ToolError) as raised:tools.calendar_list_calendars()
            self.assertNotIn(calendar_env()['CALDAV_PASSWORD'],str(raised.exception))
