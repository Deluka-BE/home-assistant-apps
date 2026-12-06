"""Fabricated REPORT failures only; no network or account data."""
import io
import logging
from unittest import TestCase
from unittest.mock import Mock, patch

from hevy_mcp.providers.calendar import provider
from hevy_mcp.providers.calendar.config import CalendarError
from hevy_mcp.providers.calendar.report_diagnostic import MAX_BODY, MAX_MESSAGE


class ReportDiagnosticTests(TestCase):
    def failure(self, status, body=b'', headers=None):
        response = provider.niquests.Response()
        response.status_code = status
        response._content = body
        response.headers.update(headers or {'Content-Type': 'application/xml'})
        response.close = close = Mock()
        session = provider.ReadSession()
        self.addCleanup(session.close)
        with patch.object(provider.niquests.Session, 'request', return_value=response) as request:
            with self.assertRaises(CalendarError) as raised:
                session.request('REPORT', 'https://caldav.icloud.com/private-calendar/',
                                data=b'<private-request/>', headers={'Authorization': 'Bearer fabricated-token'})
        close.assert_called_once()
        request.assert_called_once()  # No retries or alternative GET.
        self.assertTrue(session.failed)
        self.assertEqual(request.call_args.kwargs['data'], b'<private-request/>')
        self.assertLessEqual(len(str(raised.exception)), MAX_MESSAGE)
        self.assertIsNone(raised.exception.__cause__)
        return str(raised.exception)

    def test_400_dav_error_and_known_caldav_code(self):
        message = self.failure(400, b'<d:error xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><c:supported-collation/></d:error>')
        self.assertIn('status=400', message)
        self.assertIn('dav_error=yes', message)
        self.assertIn('error_codes=CALDAV:supported-collation', message)
        self.assertIn('content_type=application/xml', message)

    def test_403_is_not_assumed_to_be_authentication_failure(self):
        message = self.failure(403, b'<d:error xmlns:d="DAV:"><d:need-privileges/></d:error>')
        self.assertIn('status=403', message)
        self.assertIn('DAV:need-privileges', message)
        self.assertNotIn('authentication failed', message)

    def test_404(self):
        self.assertIn('status=404', self.failure(404))

    def test_409(self):
        self.assertIn('status=409', self.failure(409))

    def test_415(self):
        self.assertIn('status=415', self.failure(415))

    def test_500(self):
        self.assertIn('status=500', self.failure(500))

    def test_malformed_xml_never_echoes_parser_details(self):
        message = self.failure(400, b'<broken fabricated-password')
        self.assertIn('error_body=malformed_or_unreadable', message)
        self.assertNotIn('fabricated-password', message)
        self.assertIn('dav_error=unknown', message)

    def test_large_body_is_not_parsed(self):
        with patch('hevy_mcp.providers.calendar.report_diagnostic.etree.fromstring') as parse:
            message = self.failure(500, b'x' * (MAX_BODY + 1))
        parse.assert_not_called()
        self.assertIn('error_body=too_large', message)

    def test_sensitive_text_attributes_tags_and_headers_never_escape(self):
        secret = 'fabricated-password-and-account@example.invalid'
        body = ('<d:error xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                '<c:supported-collation detail="' + secret + '">' + secret + '</c:supported-collation>'
                '<d:responsedescription>' + secret + '</d:responsedescription>'
                '<d:href>https://caldav.icloud.com/account/calendar/</d:href>'
                '<x:private-token xmlns:x="https://secret.invalid/">SUMMARY:Personal event</x:private-token>'
                '</d:error>').encode()
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        message = self.failure(403, body, {'Content-Type': 'application/xml; boundary=' + secret,
                'Authorization': 'Bearer fabricated-token', 'Set-Cookie': secret, 'Cookie': secret,
                'Allow': secret, 'DAV': secret, 'Location': 'https://secret.invalid/'})
        for value in (secret, 'fabricated-token', 'https://', 'Personal event', 'SUMMARY', 'private-token', 'boundary='):
            self.assertNotIn(value, message + stream.getvalue())
        self.assertEqual(stream.getvalue(), '')
        self.assertIn('other_withheld', message)

    def test_unknown_content_type_is_withheld(self):
        message = self.failure(500, b'', {'Content-Type': 'application/fabricated-secret'})
        self.assertIn('content_type=withheld', message)
        self.assertNotIn('fabricated-secret', message)

    def test_dtd_entities_are_not_resolved(self):
        body = b'<!DOCTYPE error [<!ENTITY secret SYSTEM "file:///private-secret">]><error>&secret;</error>'
        with patch('hevy_mcp.providers.calendar.report_diagnostic.etree.fromstring') as parse:
            message = self.failure(500, body)
        parse.assert_not_called()
        self.assertIn('error_body=unsafe_xml', message)
        self.assertNotIn('private-secret', message)

    def test_no_dav_error_and_non_report_errors_keep_existing_behavior(self):
        self.assertIn('dav_error=no', self.failure(400, b'<response/>'))
        response = provider.niquests.Response()
        response.status_code = 403
        response._content = b''
        session = provider.ReadSession()
        self.addCleanup(session.close)
        with patch.object(provider.niquests.Session, 'request', return_value=response):
            with self.assertRaisesRegex(CalendarError, 'access denied'):
                session.request('GET', 'https://caldav.icloud.com/test.ics')

    def test_diagnostic_reaches_existing_mcp_error_boundary(self):
        from tests.test_calendar_create import CreateTests
        from hevy_mcp.providers.calendar import tools
        from mcp.server.mcpserver.exceptions import ToolError
        fixture = CreateTests()
        fixture.setUp()
        try:
            row = fixture.create()  # Mocked PUT/GET only, no network.
            response = provider.niquests.Response()
            response.status_code = 400
            response._content = b'<d:error xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><c:valid-filter/></d:error>'
            response.headers['Content-Type'] = 'application/xml'
            with patch.object(provider.niquests.Session, 'request', return_value=response) as request:
                with patch.object(provider, 'configured_provider', return_value=fixture.p):
                    with self.assertRaises(ToolError) as raised:
                        tools.calendar_list_events('2026-09-29T00:00:00Z', '2026-09-30T00:00:00Z')
            self.assertIn('status=400', str(raised.exception))
            self.assertIn('CALDAV:valid-filter', str(raised.exception))
            self.assertNotIn(row.uid, str(raised.exception))
            self.assertNotIn(fixture.cfg.password.get_secret_value(), str(raised.exception))
            request.assert_called_once()
            self.assertEqual(request.call_args.args[0], 'REPORT')
        finally:
            fixture.doCleanups()
