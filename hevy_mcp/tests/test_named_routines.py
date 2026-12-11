"""Named-routine selection with synthetic data; no Hevy/network calls."""
import asyncio
from copy import deepcopy
import importlib
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.auth.provider import AccessToken
from starlette.testclient import TestClient
from hevy_mcp import server
from hevy_mcp.client import MockHevyClient
from hevy_mcp.errors import HevyError
from app import build_app
from tests.test_addon import TOKEN, HOST, HEADERS

NAMES = {"routine_a_name": "Routine A ☀️", "routine_b_name": "Routine B☀️",
         "full_workout_name": "All round workout ☀️"}


class NamedRoutineTests(TestCase):
    def setUp(self):
        self.client = MockHevyClient(Path(__file__).parent / "fixtures/routines.json")
        for key, title in zip(("routine-a", "routine-b", "full"), NAMES.values()):
            self.client.routines[key]["title"] = title
        core = deepcopy(self.client.routines["routine-a"])
        core.update(id="daily-core", title="Daily Core")
        self.client.routines["daily-core"] = core
        self.mock = patch.object(server, "_client", return_value=self.client).start()
        self.addCleanup(patch.stopall)

    def test_current_titles_with_emoji_and_different_spacing(self):
        before = deepcopy(self.client.routines)
        result = server.hevy_get_named_routines(**NAMES)
        self.assertEqual([result.routine_a.id, result.routine_b.id, result.full_workout.id],
                         ["routine-a", "routine-b", "full"])
        self.assertEqual(result.full_workout.title, "All round workout ☀️")
        self.assertEqual(self.client.routines, before)

    def test_case_and_surrounding_whitespace_preserved_matching(self):
        result = server.hevy_get_named_routines(**{k: "  " + v.upper() + "  " for k,v in NAMES.items()})
        self.assertEqual(result.routine_b.id, "routine-b")

    def test_arbitrary_current_titles_without_role_inference(self):
        result = server.hevy_get_named_routines(**{**NAMES, "full_workout_name": "Daily Core"})
        self.assertEqual(result.full_workout.id, "daily-core")

    def test_old_titles_are_safe_actionable_tool_errors(self):
        for key, name in (("routine_a_name","Routine A"), ("routine_b_name","Routine B"),
                          ("full_workout_name","Full Workout")):
            with self.subTest(name=name), self.assertRaises(ToolError) as raised:
                server.hevy_get_named_routines(**{**NAMES,key:name})
            self.assertIn("hevy_list_routines", str(raised.exception))
            self.assertIsNone(raised.exception.__cause__)

    def test_internal_spaces_and_emoji_not_fuzzy_matched(self):
        for name in ("Routine B ☀️", "Routine B", "Routine B☀", "Routine  B☀️"):
            with self.subTest(name=name), self.assertRaises(ToolError):
                server.hevy_get_named_routines(**{**NAMES,"routine_b_name":name})

    def test_duplicate_normalized_titles_fail_without_choosing(self):
        self.client.routines["daily-core"]["title"] = " routine a ☀️ "
        with patch.object(self.client,"get_routine") as get, self.assertRaises(ToolError) as raised:
            server.hevy_get_named_routines(**NAMES)
        get.assert_not_called()
        self.assertIn("ambiguous", str(raised.exception))
        self.assertIn("hevy_get_routine", str(raised.exception))

    def test_blank_title_fails_before_client(self):
        for key in NAMES:
            self.mock.reset_mock()
            with self.subTest(key=key), self.assertRaises(ToolError):
                server.hevy_get_named_routines(**{**NAMES,key:"  "})
            self.mock.assert_not_called()

    def test_schema_requires_current_titles_no_defaults(self):
        schema = next(t for t in asyncio.run(server.mcp.list_tools()) if t.name == "hevy_get_named_routines").input_schema
        self.assertEqual(set(schema["required"]), set(NAMES))
        self.assertTrue(all("default" not in p for p in schema["properties"].values()))
        with self.assertRaises(ToolError), patch.object(self.client,"list_routines") as listing:
            asyncio.run(server.mcp.call_tool("hevy_get_named_routines", {}))
        listing.assert_not_called()

    def test_expected_api_failure_is_deliberate_tool_error(self):
        with patch.object(self.client,"list_routines",side_effect=HevyError("Hevy rate limit reached. Retry later.")):
            with self.assertRaises(ToolError) as raised:
                asyncio.run(server.mcp.call_tool("hevy_get_named_routines", NAMES))
        self.assertNotIsInstance(raised.exception, UnexpectedToolError)
        self.assertIn("rate limit", str(raised.exception))

    def test_authenticated_mcp_returns_lookup_guidance_not_generic_crash(self):
        application, _ = build_app(TOKEN, HOST)
        with TestClient(application, base_url='http://' + HOST + ':8765') as transport:
            response = transport.post("/mcp",headers={"Authorization":"Bearer " + TOKEN,
                "Accept":"application/json, text/event-stream", "MCP-Protocol-Version":"2025-11-25"},
                json={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{
                    "name":"hevy_get_named_routines","arguments":{**NAMES,"full_workout_name":"Full Workout"}}})
        self.assertEqual(response.status_code,200)
        body = response.json()
        self.assertIn("hevy_list_routines",str(body))
        self.assertNotIn("Traceback",str(body))
        self.assertNotIn("synthetic",str(body))
