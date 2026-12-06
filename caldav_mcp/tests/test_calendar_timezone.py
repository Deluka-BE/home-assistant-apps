"""Temporary read-only collection diagnostics with synthetic data only."""
import asyncio
import json
from datetime import date
from unittest.mock import patch
from icalendar import Timezone
from caldav.elements import cdav
from mcp.server import MCPServer
from hevy_mcp.providers.calendar import provider, tools
from hevy_mcp.providers.calendar.config import CalendarError
from hevy_mcp.providers.calendar.timezone_diagnostic import inspect_timezone
from tests import test_calendar
from tests.test_calendar import calendar_env


def definition():
    zone = Timezone.from_tzid("Europe/Brussels", first_date=date(2025,1,1), last_date=date(2027,1,1))
    zone["TZID"] = "Synthetic/Collection"
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + zone.to_ical().decode() + "\r\nEND:VCALENDAR\r\n"


# Reuse setup only, not the parent tests.
from unittest import TestCase
class CollectionTimezoneTests(TestCase):
    def setUp(self):
        test_calendar.CalendarTests.setUp(self)

    def test_selected_collection_propfind_depth_zero_only(self):
        self.calendar.get_properties.return_value = {cdav.CalendarTimeZone.tag: definition()}
        row = self.p.get_timezone_diagnostic(self.cid)
        args, kwargs = self.calendar.get_properties.call_args
        self.assertEqual([p.tag for p in args[0]], [cdav.CalendarTimeZone.tag])
        self.assertEqual(kwargs, {"depth": 0})
        self.assertEqual(row.validation_status, "valid_definition")
        self.assertEqual(row.tzid, "Synthetic/Collection")
        self.assertTrue(row.standard and row.daylight)
        self.calendar.search.assert_not_called()
        self.calendar.event_by_uid.assert_not_called()
        self.client.close.assert_called_once()

    def test_missing_property(self):
        self.calendar.get_properties.return_value = {}
        row = self.p.get_timezone_diagnostic(self.cid)
        self.assertFalse(row.present)
        self.assertEqual(row.parse_status, "absent")

    def test_invalid_or_unknown_id_never_requests_property(self):
        for value in ("https://p01-caldav.icloud.com/", "", "a" * 64):
            with self.assertRaises(CalendarError): self.p.get_timezone_diagnostic(value)
        self.calendar.get_properties.assert_not_called()

    def test_malformed_multiple_zones_and_unrelated_components(self):
        for payload in ("not ICS", "x" * 65537, "", definition().replace("END:VCALENDAR", "BEGIN:VEVENT\r\nUID:private\r\nEND:VEVENT\r\nEND:VCALENDAR"), definition().replace("BEGIN:VTIMEZONE", "BEGIN:VTIMEZONE\r\nTZID:Duplicate")):
            row = inspect_timezone(payload)
            self.assertNotEqual(row.validation_status, "valid_definition")
            self.assertNotIn("private", row.model_dump_json())

    def test_allowlist_and_credentials_never_escape(self):
        secret = calendar_env()["CALDAV_PASSWORD"]
        payload = definition().replace("TZID:Synthetic/Collection", "TZID:" + secret)
        payload = payload.replace("BEGIN:STANDARD", "BEGIN:STANDARD\r\nSUMMARY:private-title\r\nDESCRIPTION:" + secret + "\r\nLOCATION:private-place\r\nURL:https://private.invalid/\r\nUID:private-uid")
        row = inspect_timezone(payload, (secret,))
        self.assertIn(row.tzid, (None, "[redacted]"))
        for forbidden in (secret, "private-title", "private-place", "private.invalid", "private-uid", "BEGIN:"):
            self.assertNotIn(forbidden, row.model_dump_json())

    def test_safe_transport_failure(self):
        secret = calendar_env()["CALDAV_PASSWORD"]
        self.calendar.get_properties.side_effect = RuntimeError(secret)
        with self.assertRaises(CalendarError) as error: self.p.get_timezone_diagnostic(self.cid)
        self.assertNotIn(secret, str(error.exception))

    def test_mcp_schema_annotation_and_call(self):
        import os
        mcp = MCPServer("diagnostic test")
        with patch.dict(os.environ, calendar_env(), clear=True): tools.register(mcp)
        registered = asyncio.run(mcp.list_tools())
        tool = next(t for t in registered if t.name == "calendar_get_timezone_diagnostic")
        self.assertEqual(tool.input_schema["required"], ["calendar_id"])
        self.assertTrue(tool.annotations.read_only_hint)
        self.assertFalse(tool.annotations.destructive_hint)
        self.calendar.get_properties.return_value = {cdav.CalendarTimeZone.tag: definition()}
        with patch.object(provider, "configured_provider", return_value=self.p):
            result = asyncio.run(mcp.call_tool(tool.name, {"calendar_id": self.cid}))
        self.assertNotIn(str(self.calendar.url), str(result))
        self.assertIn("valid_definition", str(result))
