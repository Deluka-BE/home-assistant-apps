"""Create against a fake HTTP server only; never contact real iCloud."""
import asyncio
import contextlib
from datetime import datetime, timezone
import io
import logging
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape

import caldav
from icalendar import Calendar
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from hevy_mcp.providers.calendar import provider, tools
from hevy_mcp.providers.calendar.config import Settings, CalendarError
from hevy_mcp.providers.calendar.create import emoji_title
from tests.test_calendar import calendar_env


class CreateTests(TestCase):
    def setUp(self):
        self.store = {}
        self.calls = []
        self.mode = 'success'
        self.cfg = Settings.from_env(calendar_env())
        self.p = provider.CalendarProvider(self.cfg)
        self.client = provider.open_client(self.cfg)
        self.calendar = caldav.Calendar(client=self.client, url='https://caldav.icloud.com/123/calendars/test/',name='Synthetic')
        self.info = provider.calendar_info(self.calendar)
        self.p.client_factory = lambda _: provider.open_client(self.cfg)
        self.p.discover = lambda client: [(self.info,caldav.Calendar(client=client,url=str(self.calendar.url),name='Synthetic'))]
        self.args = dict(calendar_id=self.info.id,title='Fitness A',start='2026-09-29T17:00:00+02:00',end='2026-09-29T18:00:00+02:00',idempotency_key=str(uuid4()))
        self.patch = patch.object(provider.niquests.Session,'request',side_effect=self.http)
        self.patch.start(); self.addCleanup(self.patch.stop); self.addCleanup(self.client.close)

    def http(self,method,url,**kw):
        self.calls.append((method,str(url),kw))
        body = b''; status = 200; ct = 'text/calendar'
        if method == 'PUT':
            self.assertEqual(kw['headers']['If-None-Match'],'*')
            self.assertFalse(kw['allow_redirects'])
            if str(url) in self.store:
                status=412
            elif self.mode == 'failure':
                status=500; body=self.cfg.password.get_secret_value().encode()
            elif self.mode == 'timeout-before':
                raise provider.niquests.exceptions.Timeout(self.cfg.password.get_secret_value())
            else:
                self.store[str(url)] = kw['data']
                if self.mode == 'timeout-after':
                    raise provider.niquests.exceptions.Timeout(self.cfg.password.get_secret_value())
                if self.mode == 'redirect': status=307
                elif self.mode == 'ambiguous': status=204
                else: status=201
                if self.mode=='noisy-success': body=self.cfg.password.get_secret_value().encode(); ct='text/html'
        elif method == 'GET':
            if self.mode == 'get-failure':
                raise RuntimeError(self.cfg.password.get_secret_value())
            body=self.store.get(str(url),b''); status=200 if body else 404
            if self.mode == 'changed-readback': body=body.replace(b'Fitness A',b'Changed appointment')
        elif method == 'PROPFIND':
            xml = kw.get('data',b'').decode()
            if 'current-user-principal' in xml:
                href='/'; props='<d:current-user-principal><d:href>/123/principal/</d:href></d:current-user-principal>'
            elif 'calendar-home-set' in xml:
                href='/123/principal/'; props='<c:calendar-home-set><d:href>/123/calendars/</d:href></c:calendar-home-set>'
            else:
                href='/123/calendars/test/'; props='<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>Synthetic</d:displayname>'
            body=('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>'+href+'</d:href><d:propstat><d:prop>'+props+'</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>').encode(); status=207; ct='application/xml'
        elif method == 'REPORT':
            responses=''
            for href,data in self.store.items():
                responses += '<d:response><d:href>'+urlsplit(href).path+'</d:href><d:propstat><d:prop><c:calendar-data>'+escape(data.decode())+'</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
            body=('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'+responses+'</d:multistatus>').encode(); status=207; ct='application/xml'
        else:
            raise AssertionError('Unexpected test method')
        r=provider.niquests.Response(); r.status_code=status; r.reason='Synthetic'; r.url=str(url)
        r._content=body; r.headers['Content-Type']=ct
        if status==307: r.headers['Location']='https://p02-caldav.icloud.com/elsewhere/'
        return r

    def create(self,**overrides):
        return self.p.create_event(**{**self.args,**overrides})

    def test_required_roundtrip_fitness_and_read_tools(self):
        row=self.create(location='Synthetic gym',description='Synthetic training note')
        self.assertEqual(row.title,'🏋️ Fitness A')
        self.assertEqual(row.start,datetime(2026,9,29,15,tzinfo=timezone.utc))
        self.assertEqual(row.end.hour,16)
        self.assertEqual(row.location,'Synthetic gym'); self.assertEqual(row.description,'Synthetic training note')
        self.assertEqual(self.p.get_event(row.event_id),row)
        self.assertEqual(self.p.list_events('2026-09-29T00:00:00+02:00','2026-09-30T00:00:00+02:00').events,[row])
        payload=next(iter(self.store.values()))
        component=Calendar.from_ical(payload).walk('VEVENT')[0]
        for field in ('UID','DTSTAMP','DTSTART','DTEND','SUMMARY'): self.assertIn(field,component)
        self.assertTrue(component['DTSTART'].to_ical().endswith(b'Z'))
        self.assertNotIn('TZID',component['DTSTART'].params)

    def test_title_mapping_and_unicode_prefixes(self):
        for name,expected in [('Fitness A','🏋️ Fitness A'),('Afspraak bloeddonatie','🩸 Afspraak bloeddonatie'),('Algemene afspraak','📅 Algemene afspraak'),('Indaver Hooge Maey','👷 Indaver Hooge Maey'),('Oogarts','👁️ Oogarts'),('Tandarts','🦷 Tandarts'),('Garage','🚗 Garage'),('Kapper','✂️ Kapper'),('Efteling','🎢 Efteling'),('Lopen','🏃 Lopen')]:
            self.assertEqual(emoji_title(name),expected)
        for name in ('🏋️ Fitness A','🏃‍♂️ Lopen','👩🏽‍⚕️ Arts','✂️ Kapper','👁️ Oogarts','🇧🇪 Afspraak','1️⃣ Afspraak','👨‍👩‍👧‍👦 Familie','🏴󠁧󠁢󠁳󠁣󠁴󠁿 Afspraak'):
            self.assertEqual(emoji_title(name),name)
        self.assertEqual(emoji_title('1 afspraak'),'📅 1 afspraak')
        self.assertEqual(emoji_title('  Fitness A  '),'🏋️ Fitness A')

    def test_shopping_mapping_case_insensitive_whole_words(self):
        for title in ('Winkelen met Chantal', 'Boodschappen doen', 'Shopping met Chantal', 'SHOPPING met Chantal'):
            with self.subTest(title=title):
                self.assertEqual(emoji_title(title), '🛒 ' + title)
        self.assertEqual(emoji_title('shoppinglijst'), '📅 shoppinglijst')

    def test_shopping_preserves_existing_emoji_exactly(self):
        for title in ('🛒 Winkelen met Chantal', '👩🏽‍⚕️ Shopping met Chantal', '📅 Boodschappen doen'):
            self.assertEqual(emoji_title(title), title)

    def test_create_and_get_use_different_requests_not_uid_as_href(self):
        row = self.create()
        put, readback = self.calls[-2:]
        self.assertEqual((put[0], readback[0]), ('PUT', 'GET'))
        self.assertEqual(put[1], readback[1])
        self.assertTrue(readback[1].endswith('.ics'))
        self.assertNotIn('@hevy-personal-mcp', readback[1])
        self.assertEqual(self.p.get_event(row.event_id), row)
        method, url, kwargs = self.calls[-1]
        self.assertEqual(method, 'GET')
        self.assertEqual(url, readback[1])
        self.assertNotIn('Depth', kwargs['headers'])
        self.assertTrue(row.event_id.startswith('ce2.'))
        decoded = self.p.event_ids.decode(row.event_id)
        self.assertEqual((decoded['c'], decoded['u'], decoded['o']), (self.info.id, row.uid, None))

    def test_simulated_report_failure_after_successful_create_readback(self):
        row = self.create()
        original = self.http
        def reject_report(method, url, **kwargs):
            if method == 'REPORT':
                result = provider.niquests.Response()
                result.status_code = 400
                result._content = b'<d:error xmlns:d="DAV:"/> '
                result.headers['Content-Type'] = 'application/xml'
                return result
            return original(method, url, **kwargs)
        with patch.object(provider.niquests.Session, 'request', side_effect=reject_report):
            self.assertEqual(self.p.get_event(row.event_id), row)
        self.assertEqual(len(self.store), 1)
        self.assertEqual(sum(method == 'PUT' for method, _, _ in self.calls), 1)

    def test_existing_leading_emoji_preserved_in_stored_summary(self):
        self.assertEqual(self.create(title='🏃‍♂️ Lopen').title,'🏃‍♂️ Lopen')

    def test_external_resource_name_is_independent_of_uid(self):
        from tests.test_calendar import event
        href = str(self.calendar.url) + 'external-resource-name.ics'
        self.store[href] = event().data.encode()
        row = self.p.list_events('2026-09-27T00:00:00Z', '2026-09-28T00:00:00Z').events[0]
        self.assertEqual(self.p.get_event(row.event_id), row)
        self.assertEqual(row.uid, 'synthetic-event')
        self.assertFalse(any(url.endswith('synthetic-event.ics') for _, url, _ in self.calls))

    def test_recurring_absolute_and_floating_instance_roundtrip(self):
        from tests.test_calendar import event
        for floating in (False, True):
            with self.subTest(floating=floating):
                suffix = '' if floating else 'Z'
                self.store.clear()
                self.store[str(self.calendar.url) + 'recurring.ics'] = event(
                    'DTSTART:20260927T100000' + suffix,
                    'DTEND:20260927T110000' + suffix,
                    'RRULE:FREQ=DAILY;COUNT=3\r\n').data.encode()
                rows = self.p.list_events('2026-09-27T00:00:00Z', '2026-09-30T00:00:00Z').events
                self.assertEqual(len(rows), 3)
                self.assertEqual(self.p.get_event(rows[1].event_id), rows[1])

    def test_get_malformed_tampered_and_wrong_calendar_identifiers(self):
        row = self.create()
        for value in ('not-an-id', provider.token([self.info.id, '', None]), provider.token([self.info.id, row.uid, 1])):
            with self.subTest(value=value), self.assertRaisesRegex(CalendarError, 'Invalid event_id'):
                self.p.get_event(value)
        with self.assertRaisesRegex(CalendarError, 'Selected calendar was not found'):
            self.p.get_event(self.p.event_ids.encode('f' * 64, self.p.event_ids.decode(row.event_id)['r'], row.uid, None))
        with self.assertRaisesRegex(CalendarError, 'not found'):
            self.p.get_event(self.p.event_ids.encode(self.info.id, self.p.event_ids.decode(row.event_id)['r'], 'different-uid', None))

    def test_get_disappeared_resource(self):
        row = self.create()
        self.store.clear()
        with self.assertRaisesRegex(CalendarError, 'not found'):
            self.p.get_event(row.event_id)

    def test_floating_create_is_explicit_and_roundtrips(self):
        row=self.create(start='2026-09-28T18:00:00',end='2026-09-28T18:15:00',floating=True)
        self.assertTrue(row.floating); self.assertIsNone(row.start.tzinfo)
        self.assertEqual(row.start,datetime(2026,9,28,18))
        payload=next(iter(self.store.values()))
        self.assertIn(b'DTSTART:20260928T180000',payload)
        self.assertNotIn(b'TZID',payload)
        self.assertEqual(self.p.get_event(row.event_id),row)

    def test_all_day_exclusive_date(self):
        row=self.create(start='2026-09-29',end='2026-10-01',all_day=True)
        self.assertTrue(row.all_day); self.assertFalse(row.floating)
        self.assertIn(b'DTSTART;VALUE=DATE:20260929',next(iter(self.store.values())))
        self.assertEqual(row.end.isoformat(),'2026-10-01')
        self.assertEqual(self.p.get_event(row.event_id),row)

    def test_offset_and_dst_boundaries_roundtrip(self):
        for a,b,expected in [('2026-03-29T01:30:00+01:00','2026-03-29T03:30:00+02:00',0),('2026-10-25T02:30:00+02:00','2026-10-25T02:30:00+01:00',0),('2026-12-01T17:00:00+01:00','2026-12-01T18:00:00+01:00',16)]:
            row=self.create(start=a,end=b,idempotency_key=str(uuid4()))
            self.assertEqual(row.start.hour,expected)
            self.assertEqual(self.p.get_event(row.event_id),row)

    def test_icalendar_escaping_no_property_injection(self):
        description='Synthetic commas, semicolon; slash \\ and newline\nBEGIN:VEVENT\nSUMMARY:injected'
        row=self.create(title='Unknown; comma, backslash \\',location='Room, A; B',description=description)
        self.assertEqual(row.description,description)
        self.assertEqual(len(Calendar.from_ical(next(iter(self.store.values()))).walk('VEVENT')),1)
        self.assertEqual(self.p.get_event(row.event_id),row)

    def test_invalid_input_rejected_before_network(self):
        cases=[{'title':''},{'title':'  '},{'title':'\u200b\ufe0f'},{'title':'bad\nSUMMARY:injected'}, {'title':'x'*501}, {'location':'x'*1001}, {'description':'x'*10001}, {'description':'bad\x00'}, {'title':'\ud800'}, {'calendar_id':'https://p01-caldav.icloud.com/'}, {'idempotency_key':'not UUID'}, {'end':self.args['start']}, {'end':'2026-09-29T16:00:00+02:00'}, {'start':'bad'}, {'start':'2026-09-29T17:00:00'}, {'start':'2026-09-29','all_day':False}, {'all_day':True}, {'floating':True}, {'all_day':True,'floating':True}, {'start':'2026-09-29T17:00:00.5+02:00'}, {'start':'2026-09-29T17:00:00+02:99'}]
        for case in cases:
            with self.subTest(case=case),self.assertRaises(CalendarError): self.create(**case)
        self.assertEqual(self.calls,[])

    def test_unknown_calendar_never_writes(self):
        with self.assertRaisesRegex(CalendarError,'not found'): self.create(calendar_id='a'*64)
        self.assertEqual(self.calls,[])

    def test_repeated_same_key_is_idempotent(self):
        a=self.create(); b=self.create()
        self.assertEqual(a,b); self.assertEqual(len(self.store),1)
        puts=[c for c in self.calls if c[0]=='PUT']
        self.assertEqual(len(puts),2); self.assertEqual(puts[0][1],puts[1][1])

    def test_changed_request_same_key_is_conflict_not_update(self):
        self.create(); before=dict(self.store)
        with self.assertRaisesRegex(CalendarError,'Idempotency conflict'): self.create(title='Garage')
        self.assertEqual(self.store,before)

    def test_timeout_after_commit_then_retry_same_key(self):
        self.mode='timeout-after'
        with self.assertRaisesRegex(CalendarError,'same idempotency_key'): self.create()
        self.assertEqual(len(self.store),1)
        self.assertEqual(len(self.calls),1)  # no automatic second request
        self.mode='success'; row=self.create()
        self.assertEqual(len(self.store),1); self.assertEqual(row.title,'🏋️ Fitness A')

    def test_timeout_before_commit_then_retry_same_key(self):
        self.mode='timeout-before'
        with self.assertRaises(CalendarError): self.create()
        self.assertEqual(self.store,{})
        self.mode='success'; self.create()
        self.assertEqual(len(self.store),1)

    def test_ambiguous_success_and_redirect_fail_closed(self):
        for mode in ('ambiguous','redirect'):
            self.mode=mode; self.calls.clear(); self.store.clear()
            with self.assertRaisesRegex(CalendarError,'same idempotency_key'): self.create()
            self.assertEqual(len(self.calls),1)
            self.assertEqual(len(self.store),1)

    def test_failed_server_and_readback_never_retry(self):
        for mode in ('failure','get-failure','changed-readback'):
            self.mode=mode; self.calls.clear(); self.store.clear()
            with self.assertRaises(CalendarError) as error: self.create()
            self.assertNotIn(self.cfg.password.get_secret_value(),str(error.exception))
            self.assertEqual(len([c for c in self.calls if c[0]=='PUT']),1)

    def test_write_scope_single_use_and_only_matching_resource(self):
        session=provider.ReadSession(); self.addCleanup(session.close)
        target='https://p01-caldav.icloud.com/123/calendars/test/new.ics'; payload=b'synthetic'
        headers={'If-None-Match':'*','Content-Type':'text/calendar; charset=utf-8'}
        for method in ('PUT','DELETE','PATCH','POST','MOVE'):
            with self.assertRaises(CalendarError):session.request(method,target,data=payload,headers=headers)
        with session.create_scope(target,payload):
            with self.assertRaises(CalendarError):session.request('PUT',target+'extra',data=payload,headers=headers)
            with self.assertRaises(CalendarError):session.request('PUT',target,data=b'other',headers=headers)
            with self.assertRaises(CalendarError):session.request('PUT',target,data=payload,headers={'Content-Type':headers['Content-Type']})
            session.request('PUT',target,data=payload,headers=headers)
            with self.assertRaises(CalendarError):session.request('PUT',target,data=payload,headers=headers)
        self.assertEqual(len(self.calls),1)

    def test_mcp_write_annotation_schema_and_error_redaction(self):
        mcp=MCPServer('create test')
        with patch.dict(os.environ,calendar_env(),clear=True): tools.register(mcp)
        tool=next(t for t in asyncio.run(mcp.list_tools()) if t.name=='calendar_create_event')
        self.assertFalse(tool.annotations.read_only_hint); self.assertTrue(tool.annotations.idempotent_hint)
        self.assertEqual(set(tool.input_schema['required']),{'calendar_id','title','start','end','idempotency_key'})
        with patch.object(provider,'configured_provider',return_value=self.p):
            result=asyncio.run(mcp.call_tool('calendar_create_event',self.args))
            self.assertIn('Fitness A',str(result))
            for args in ({**self.args,'all_day':self.cfg.password.get_secret_value()}, {**self.args,'title':self.cfg.password.get_secret_value()}, {**self.args,self.cfg.password.get_secret_value():'unexpected field'}):
                with self.assertRaises(ToolError) as error:asyncio.run(mcp.call_tool('calendar_create_event',args))
                self.assertNotIn(self.cfg.password.get_secret_value(),str(error.exception))

    def test_failure_logs_do_not_contain_credentials_or_raw_response(self):
        stream=io.StringIO(); handler=logging.StreamHandler(stream); root=logging.getLogger(); root.addHandler(handler)
        try:
            for mode in ('failure','timeout-after','changed-readback'):
                self.mode=mode; self.store.clear()
                with self.assertRaises(CalendarError): self.create()
        finally:root.removeHandler(handler)
        self.assertNotIn(self.cfg.password.get_secret_value(),stream.getvalue())
        self.assertNotIn('BEGIN:VCALENDAR',stream.getvalue())

    def test_real_principal_and_home_discovery_create_and_read(self):
        self.p=provider.CalendarProvider(self.cfg)
        calendars=self.p.list_calendars().calendars
        self.assertEqual(calendars[0].id,self.args['calendar_id'])
        row=self.create()
        self.assertEqual(self.p.get_event(row.event_id),row)
        self.assertEqual({c[0] for c in self.calls},{'PROPFIND','PUT','GET'})
        for method,url,kw in self.calls:
            self.assertTrue(kw['verify'])
            self.assertFalse(kw['allow_redirects'])
            self.assertIsNotNone(kw['auth'])

    def test_retry_after_provider_restart_same_resource(self):
        a=self.create(); old=self.p
        self.p=provider.CalendarProvider(self.cfg)
        self.p.discover=old.discover
        self.assertEqual(self.create(),a)
        self.assertEqual(len(self.store),1)

    def test_success_response_body_is_not_parsed_or_logged(self):
        self.mode='noisy-success'
        stream=io.StringIO(); handler=logging.StreamHandler(stream); root=logging.getLogger(); root.addHandler(handler)
        try: self.assertEqual(self.create().title,'🏋️ Fitness A')
        finally:root.removeHandler(handler)
        self.assertNotIn(self.cfg.password.get_secret_value(),stream.getvalue())

    def test_secured_http_mcp_create_then_read_and_unauthorized_no_write(self):
        from starlette.testclient import TestClient
        from app import build_app
        token = 'synthetic-only-bearer-' + 'x' * 32
        with patch.dict(os.environ, calendar_env(), clear=True):
            application, _ = build_app(token, 'local-caldav-mcp')
        with TestClient(application,base_url='http://local-caldav-mcp:8765') as transport, patch.object(provider,'configured_provider',return_value=self.p):
            message={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'calendar_create_event','arguments':self.args}}
            self.assertEqual(transport.post('/mcp',json=message).status_code,401)
            self.assertEqual(self.store,{})
            headers={'Authorization':'Bearer '+token,'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-11-25'}
            response=transport.post('/mcp',headers=headers,json=message)
            self.assertEqual(response.status_code,200)
            self.assertFalse(response.json()['result'].get('isError',False))
            row=response.json()['result']['structuredContent']
            self.assertEqual(row['title'],'🏋️ Fitness A')
            message['params']={'name':'calendar_get_event','arguments':{'event_id':row['event_id']}}
            reread=transport.post('/mcp',headers=headers,json=message).json()['result']['structuredContent']
            self.assertEqual(reread,row)
