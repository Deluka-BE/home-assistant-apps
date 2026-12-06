"""Inspect real prepared HTTP requests; synthetic transport, no iCloud access."""
import base64
import io
import logging
from unittest import TestCase
from unittest.mock import patch

from hevy_mcp.providers.calendar import provider, mutate
from hevy_mcp.providers.calendar.config import CalendarError
from tests import test_calendar, test_calendar_create


class PreparedMutationAuthTests(TestCase):
    def setUp(self):
        self.f = test_calendar_create.CreateTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        # Remove the old fixture's pre-preparation mock. Session.request and
        # prepare_request execute normally; send sees PreparedRequest with auth.
        self.f.patch.stop()
        self.requests = []
        self.target = str(self.f.calendar.url) + 'synthetic.ics'
        self.etag = '"revision-1"'
        self.failure = None
        self.f.store[self.target] = test_calendar.event().data.encode()
        self.patch = patch.object(provider.niquests.Session, 'send', autospec=True,
                                  side_effect=self.send)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def send(self, session, request, **kwargs):
        self.requests.append((request, kwargs))
        expected = 'Basic ' + base64.b64encode(
            (self.f.cfg.username + ':' + self.f.cfg.password.get_secret_value()).encode()
        ).decode()
        # Boolean assertion avoids printing credentials if the regression returns.
        self.assertTrue(request.headers.get('Authorization') == expected,
                        'Prepared CalDAV request must authenticate')
        self.assertIs(kwargs['verify'], True)
        self.assertEqual(kwargs['timeout'], self.f.cfg.timeout)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertFalse(session.trust_env)
        self.assertIsNone(session.auth)
        self.assertEqual(session.get_adapter(request.url).max_retries.total, 0)
        if self.failure is not None and request.method == self.failure[0]:
            outcome, phase = self.failure[1:]
            if phase == 'after' and request.method == 'PUT':
                self.f.store[request.url] = request.body
            if isinstance(outcome, Exception):
                raise outcome
            response = provider.niquests.Response()
            response.status_code = outcome
            response._content = b'private-response fabricated-token'
            response.headers.update({'Content-Type': 'text/html',
                                     'Location': 'https://caldav.icloud.com/private-resource/',
                                     'Set-Cookie': 'fabricated-cookie',
                                     'WWW-Authenticate': 'Basic realm="fabricated-token"'})
        else:
            if request.method == 'DELETE':
                self.f.store.pop(request.url, None)
                response = provider.niquests.Response()
                response.status_code = 204
                response._content = b''
            elif request.method == 'PUT' and 'If-Match' in request.headers:
                self.assertEqual(request.headers['If-Match'], self.etag)
                self.assertEqual(request.headers['Content-Type'], 'text/calendar; charset=utf-8')
                self.f.store[request.url] = request.body
                response = provider.niquests.Response()
                response.status_code = 204
                response._content = b''
            else:
                response = self.f.http(request.method, request.url,
                                       data=request.body, headers=request.headers,
                                       allow_redirects=kwargs['allow_redirects'])
            if request.method == 'GET':
                response.headers['ETag'] = self.etag
        response.request = request
        response.url = request.url
        response._content_consumed = True
        return response

    def token(self, recurring=False):
        identity = None
        self.f.store[self.target] = test_calendar.event().data.encode()
        if recurring:
            self.f.store[self.target] = test_calendar.event(
                extra='RRULE:FREQ=DAILY;COUNT=5\r\n').data.encode()
            identity = {'kind': 'absolute', 'value': '2026-09-29T10:00:00+00:00'}
        return self.f.p.event_ids.encode(self.f.info.id, 'synthetic.ics',
                                       'synthetic-event', identity)

    def methods(self):
        return [r.method for r, _ in self.requests]

    def update(self):
        return self.f.p.update_event(self.token(), 'Fitness A',
                                    '2026-09-27T12:00:00Z', '2026-09-27T13:00:00Z')

    def test_mutation_resource_get_and_recurring_occurrence_put_authenticate(self):
        token = self.token(True)
        before = self.f.store[self.target]
        self.assertEqual(self.f.p.delete_event(token), {'deleted': True, 'event_id': token})
        self.assertEqual(self.methods(), ['GET', 'PUT'])
        self.assertEqual(self.requests[1][0].headers['If-Match'], self.etag)
        self.assertEqual(self.f.store[self.target].replace(b'EXDATE:20260929T100000Z\r\n', b''), before)

    def test_update_resource_get_put_and_readback_authenticate(self):
        self.assertEqual(self.update().title, '🏋️ Fitness A')
        self.assertEqual(self.methods(), ['GET', 'PUT', 'GET'])
        self.assertEqual(self.requests[1][0].headers['If-Match'], self.etag)

    def test_standalone_delete_resource_get_and_delete_authenticate(self):
        token = self.token()
        self.assertEqual(self.f.p.delete_event(token), {'deleted': True, 'event_id': token})
        self.assertEqual(self.methods(), ['GET', 'DELETE'])
        self.assertEqual(self.requests[1][0].headers['If-Match'], self.etag)
        self.assertNotIn(self.target, self.f.store)

    def test_create_remains_authenticated_and_conditional(self):
        self.f.create()
        self.assertEqual(self.methods(), ['PUT', 'GET'])
        self.assertEqual(self.requests[0][0].headers['If-None-Match'], '*')
        self.assertNotIn('If-Match', self.requests[0][0].headers)
        self.requests.clear()
        self.f.create()  # Existing conditional-create 412 still reads back once.
        self.assertEqual(self.methods(), ['PUT', 'GET'])

    def test_discovery_list_and_resource_get_remain_authenticated_without_uid_report(self):
        self.f.p.discover = lambda client: provider.CalendarProvider.discover(self.f.p, client)
        self.assertEqual(len(self.f.p.list_calendars().calendars), 1)
        self.assertTrue(all(method == 'PROPFIND' for method in self.methods()))
        self.requests.clear()
        rows = self.f.p.list_events('2026-09-27T00:00:00Z', '2026-09-28T00:00:00Z').events
        self.assertEqual(len(rows), 1)
        reports = [r for r, _ in self.requests if r.method == 'REPORT']
        self.assertEqual(len(reports), 1)
        self.assertNotIn(b'prop-filter', reports[0].body)
        self.requests.clear()
        with patch.object(provider.caldav.Calendar, 'event_by_uid', side_effect=AssertionError('UID lookup')), \
             patch.object(provider.caldav.Calendar, 'search', side_effect=AssertionError('search')), \
             patch.object(provider.caldav.Event, 'load', side_effect=AssertionError('multiget')):
            self.assertEqual(self.f.p.get_event(rows[0].event_id), rows[0])
        self.assertNotIn('REPORT', self.methods())
        self.assertEqual(self.methods().count('GET'), 1)
        self.assertEqual(self.requests[-1][0].url, self.target)

    def fail_operation(self, kind, status, phase=None):
        token = self.token(kind == 'occurrence')
        method = 'DELETE' if kind == 'standalone' else 'PUT'
        self.failure = (method, status, phase)
        if kind == 'update':
            return self.update()
        return self.f.p.delete_event(token)

    def test_412_conflict_no_retry_for_all_mutations(self):
        for kind in ('update', 'occurrence', 'standalone'):
            self.requests.clear()
            with self.subTest(kind=kind), self.assertRaisesRegex(CalendarError, 'changed since'):
                self.fail_operation(kind, 412)
            self.assertEqual(self.methods(), ['GET', 'DELETE' if kind == 'standalone' else 'PUT'])

    def test_write_redirects_rejected_without_followup_for_all_mutations(self):
        for kind in ('update', 'occurrence', 'standalone'):
            for status in (301, 302, 303, 307, 308):
                self.requests.clear()
                with self.subTest(kind=kind, status=status), self.assertRaisesRegex(CalendarError, 'not confirmed'):
                    self.fail_operation(kind, status)
                self.assertEqual(self.methods(), ['GET', 'DELETE' if kind == 'standalone' else 'PUT'])

    def test_ambiguous_transport_outcomes_not_retried_for_all_mutations(self):
        for kind in ('update', 'occurrence', 'standalone'):
            for phase in ('before', 'after'):
                self.requests.clear()
                outcome = provider.niquests.exceptions.Timeout('fabricated-token private-resource')
                with self.subTest(kind=kind, phase=phase), self.assertRaises(CalendarError) as error:
                    self.fail_operation(kind, outcome, phase)
                if kind == 'occurrence':
                    self.assertIn('ambiguous', str(error.exception))
                self.assertNotIn('fabricated', str(error.exception))
                self.assertEqual(self.methods(), ['GET', 'DELETE' if kind == 'standalone' else 'PUT'])

    def test_occurrence_accepted_but_ambiguous_status_is_not_retried(self):
        with self.assertRaisesRegex(CalendarError, 'ambiguous.*no automatic retry'):
            self.fail_operation('occurrence', 202, 'after')
        self.assertEqual(self.methods(), ['GET', 'PUT'])

    def test_mutation_get_redirect_and_failure_have_no_write_or_fallback(self):
        for status in (301, 302, 307, 308, 401, 403, 412, 500):
            self.requests.clear()
            self.failure = ('GET', status, None)
            with self.subTest(status=status), self.assertRaises(CalendarError):
                self.f.p.delete_event(self.token(True))
            self.assertEqual(self.methods(), ['GET'])

    def test_401_and_403_are_distinct_and_errors_logs_are_credential_safe(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logger = logging.getLogger()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        original_level = logger.level
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.setLevel, original_level)
        for kind in ('update', 'occurrence', 'standalone'):
            for method in ('GET', 'DELETE' if kind == 'standalone' else 'PUT'):
                for status, expected in ((401, 'authentication failed'), (403, 'access denied')):
                    self.requests.clear()
                    token = self.token(kind == 'occurrence')
                    self.failure = (method, status, None)
                    with self.subTest(kind=kind, method=method, status=status), self.assertRaisesRegex(CalendarError, expected) as error:
                        if kind == 'update':
                            self.update()
                        else:
                            self.f.p.delete_event(token)
                    message = str(error.exception)
                    self.assertIn(str(status), message)
                    self.assertNotIn('password', message)
                    self.assertLess(len(message), 200)
                    combined = message + output.getvalue()
                    for secret in (self.f.cfg.username, self.f.cfg.password.get_secret_value(),
                                   'Authorization', 'Basic ', 'fabricated-token', 'fabricated-cookie',
                                   self.target, 'private-resource', 'private-response'):
                        self.assertTrue(secret not in combined, 'Sensitive HTTP data must not escape')
                    self.assertEqual(self.methods(), ['GET'] if method == 'GET' else ['GET', method])

    def test_one_shot_guard_still_rejects_second_write(self):
        client = provider.open_client(self.f.cfg)
        self.addCleanup(client.close)
        payload = self.f.store[self.target]
        with client.session.mutation_scope('PUT', self.target, self.etag, payload):
            response = mutate._request(client, 'PUT', self.target, data=payload,
                                       headers={'If-Match': self.etag, 'Content-Type': 'text/calendar; charset=utf-8'})
            response.close()
            with self.assertRaisesRegex(CalendarError, 'destination policy'):
                mutate._request(client, 'PUT', self.target, data=payload,
                                headers={'If-Match': self.etag, 'Content-Type': 'text/calendar; charset=utf-8'})
        self.assertEqual(self.methods(), ['PUT'])

    def test_resource_scope_still_rejects_other_target_and_second_get(self):
        client = provider.open_client(self.f.cfg)
        self.addCleanup(client.close)
        with client.session.resource_get_scope(self.target):
            with self.assertRaisesRegex(CalendarError, 'destination rejected'):
                mutate._request(client, 'GET', self.target + '.other')
            self.assertEqual(self.requests, [])
            response = mutate._request(client, 'GET', self.target)
            response.close()
            with self.assertRaisesRegex(CalendarError, 'destination rejected'):
                mutate._request(client, 'GET', self.target)
        self.assertEqual(self.methods(), ['GET'])

    def test_wrong_etag_or_payload_is_rejected_before_preparation(self):
        client = provider.open_client(self.f.cfg)
        self.addCleanup(client.close)
        payload = self.f.store[self.target]
        for wrong_etag, wrong_payload in ((True, False), (False, True)):
            with client.session.mutation_scope('PUT', self.target, self.etag, payload):
                with self.assertRaises(CalendarError):
                    mutate._request(client, 'PUT', self.target,
                                    data=b'changed' if wrong_payload else payload,
                                    headers={'If-Match': '"wrong"' if wrong_etag else self.etag,
                                             'Content-Type': 'text/calendar; charset=utf-8'})
        self.assertEqual(self.requests, [])
