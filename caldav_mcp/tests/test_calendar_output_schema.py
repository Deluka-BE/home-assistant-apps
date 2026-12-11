"""Validate advertised output contracts with date-time format checking enabled."""
import copy
from datetime import date, datetime, timezone
import os
import re
from unittest import TestCase
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import AwareDatetime, TypeAdapter, ValidationError
from mcp.server import MCPServer

from hevy_mcp.providers.calendar.models import CalendarEvent, CalendarInfo, Events
from hevy_mcp.providers.calendar.tools import register
from tests.test_calendar import calendar_env


class CalendarOutputSchemaTests(TestCase):
    def setUp(self):
        # jsonschema's optional RFC3339 dependency is absent in the test venv.
        # Register a local strict checker so naive datetimes cannot silently pass.
        self.formats = FormatChecker()

        @self.formats.checks('date-time', raises=(ValueError, ValidationError))
        def date_time(value):
            if not isinstance(value, str):
                return True
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}'
                                r'(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})', value):
                return False
            TypeAdapter(AwareDatetime).validate_python(value)
            return True

        self.mcp = MCPServer('output schema regression')
        with patch.dict(os.environ, calendar_env(), clear=True):
            register(self.mcp)
        self.rows = [
            self.event(datetime(2026, 12, 11, 10), datetime(2026, 12, 11, 11), floating=True),
            self.event(datetime(2026, 12, 11, 10, tzinfo=timezone.utc),
                       datetime(2026, 12, 11, 11, tzinfo=timezone.utc)),
            self.event(date(2026, 12, 11), date(2026, 12, 12), all_day=True),
        ]

    def event(self, start, end, **flags):
        return CalendarEvent(event_id='synthetic', uid='synthetic', title='Synthetic',
                             start=start, end=end, calendar=CalendarInfo(id='synthetic', name='Synthetic'),
                             all_day=flags.pop('all_day', False),
                             **flags)

    def validator(self, schema):
        return Draft202012Validator(schema, format_checker=self.formats)

    def test_strict_checker_rejects_original_floating_contract(self):
        old_time = {'anyOf': [{'type': 'string', 'format': 'date-time'},
                              {'type': 'string', 'format': 'date'}]}
        validator = self.validator(old_time)
        self.assertFalse(validator.is_valid('2026-12-11T10:00:00'))
        self.assertTrue(validator.is_valid('2026-12-11T10:00:00Z'))
        self.assertTrue(validator.is_valid('2026-12-11'))

    def test_all_event_returning_tools_accept_preserved_time_values(self):
        for name in ('calendar_list_events', 'calendar_get_event',
                     'calendar_create_event', 'calendar_update_event'):
            tool = self.mcp._tool_manager.get_tool(name)
            values = [Events(events=self.rows)] if name == 'calendar_list_events' else self.rows
            for value in values:
                with self.subTest(tool=name, value=type(value).__name__):
                    result = tool.fn_metadata.convert_result(value).structured_content
                    self.validator(tool.output_schema).validate(result)
                    row = result['events'][0] if name == 'calendar_list_events' else result
                    if row['floating']:
                        self.assertEqual(row['start'], '2026-12-11T10:00:00')
                        self.assertEqual(row['end'], '2026-12-11T11:00:00')

    def test_local_datetime_branch_does_not_accept_arbitrary_strings(self):
        tool = self.mcp._tool_manager.get_tool('calendar_get_event')
        valid = tool.fn_metadata.convert_result(self.rows[0]).structured_content
        for field in ('start', 'end'):
            for invalid in ('not-a-date', '2026-12-11T25:00:00', '2026-13-11T10:00:00',
                            '2026-12-11T10:00:00+99:00', '2026-12-11T10:00:00junk'):
                with self.subTest(field=field, invalid=invalid):
                    value = copy.deepcopy(valid)
                    value[field] = invalid
                    self.assertFalse(self.validator(tool.output_schema).is_valid(value))
