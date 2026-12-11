"""No real Hevy requests: fixture-backed regression tests for additive tools."""
import asyncio
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from hevy_mcp import server
from hevy_mcp.client import HevyClient, MockHevyClient
from hevy_mcp.errors import HevyError, SyncBlocked
from hevy_mcp.providers.hevy import extensions as ext
from hevy_mcp.providers.hevy.workout_create import CompletedWorkout, create_workout
from tests.test_create_workout import INPUT


def completed():
    return {"id": "workout-1", "title": "Session", "description": "keep notes",
            "start_time": "2026-01-01T10:00:00Z", "end_time": "2026-01-01T11:00:00Z",
            "updated_at": "2026-01-01T11:00:01Z", "exercises": [
                {"exercise_template_id": "BENCH", "notes": "form", "superset_id": None,
                 "sets": [{"type": "warmup", "weight_kg": 20, "reps": 10},
                          {"type": "normal", "weight_kg": 50, "reps": 5, "rpe": 8}]}]}


ROUTINE = {"title": "New routine", "notes": "Remember form", "folder_id": 4,
           "exercises": [{"exercise_template_id": "BENCH", "rest_seconds": 90,
                          "notes": "slow", "sets": [{"weight_kg": 50, "rep_range": {"start": 8, "end": 12}}]}]}
START, END = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"


class ExtensionTests(TestCase):
    def setUp(self):
        self.client = MockHevyClient(Path(__file__).parent / "fixtures/routines.json")
        self.client.templates.update({"BENCH": {"id": "BENCH", "title": "Incline Chest Press", "type": "weight_reps", "equipment": "machine"},
                                      "CALF": {"id": "CALF", "title": "Calf Raise"}})
        self.client.workouts["workout-1"] = completed()

    def test_search_case_insensitive_all_terms_and_metadata(self):
        result = ext.search(self.client, "CHEST incline")
        self.assertTrue(result.scan_complete)
        self.assertEqual([e.exercise_template_id for e in result.exercises], ["BENCH"])
        self.assertEqual(result.exercises[0].equipment, "machine")

    def test_template_lookup_and_invalid_id_no_network(self):
        self.assertEqual(ext.template(self.client, "BENCH").type, "weight_reps")
        with patch.object(self.client, "get_exercise_template") as request:
            for identifier in ("", "bad/id", " ", None):
                with self.assertRaises(ValidationError):
                    ext.template(self.client, identifier)
            request.assert_not_called()
        with self.assertRaises(HevyError):
            ext.template(self.client, "NOT_FOUND")

    def test_search_explicit_pagination_and_empty(self):
        pages = [{"page": 1, "page_count": 2, "exercise_templates": [{"id": "BENCH", "title": "Bench"}]},
                 {"page": 2, "page_count": 2, "exercise_templates": [{"id": "CALF", "title": "Bench calf"}]}]
        with patch.object(self.client, "list_exercise_templates", side_effect=pages) as request:
            first = ext.search(self.client, "bench", max_pages=1)
            self.assertFalse(first.scan_complete)
            self.assertEqual(first.next_page, 2)
            second = ext.search(self.client, "bench", start_page=first.next_page)
            self.assertTrue(second.scan_complete)
            self.assertEqual(request.call_args_list[1].args, (2, 100))
        with patch.object(self.client, "list_exercise_templates", return_value={"page": 1, "page_count": 0, "exercise_templates": []}):
            self.assertTrue(ext.search(self.client, "anything").scan_complete)

    def test_bad_pagination_duplicate_and_changed_count_fail_closed(self):
        for response in ({"page": 1, "page_count": 0, "exercise_templates": [{"id": "x", "title": "x"}]},
                         {"page": 1, "page_count": True, "exercise_templates": []},
                         {"page": 1, "page_count": 1, "exercise_templates": []}):
            with patch.object(self.client, "list_exercise_templates", return_value=response), self.assertRaises(HevyError):
                ext.search(self.client, "x")
        for count in (2, 3):
            pages = [{"page": 1, "page_count": 2, "exercise_templates": [{"id": "x", "title": "x"}]},
                     {"page": 2, "page_count": count, "exercise_templates": [{"id": "x", "title": "x"}]}]
            with patch.object(self.client, "list_exercise_templates", side_effect=pages), self.assertRaises(HevyError):
                ext.search(self.client, "x")

    def test_exact_official_client_routes_and_page_limit(self):
        client = HevyClient("test-only")
        with patch.object(client, "_request", return_value={}) as request:
            client.list_exercise_templates(2, 100)
            client.get_exercise_template("BENCH")
            client.create_routine({"routine": ROUTINE})
            client.update_workout("id/encoded", {"workout": {}})
        self.assertEqual(request.call_args_list[0].args, ("GET", "/v1/exercise_templates?page=2&pageSize=100"))
        self.assertEqual(request.call_args_list[1].args, ("GET", "/v1/exercise_templates/BENCH"))
        self.assertEqual(request.call_args_list[2].args[:2], ("POST", "/v1/routines"))
        self.assertEqual(request.call_args_list[3].args[:2], ("PUT", "/v1/workouts/id%2Fencoded"))
        with self.assertRaises(HevyError):
            client.list_exercise_templates(1, 101)

    def test_routine_creation_preserves_order_metadata_and_originals(self):
        original = deepcopy(self.client.routines)
        value = deepcopy(ROUTINE)
        value["exercises"].append({"exercise_template_id": "CALF", "sets": [{"weight_kg": 0, "reps": 15}, {"weight_kg": 5, "reps": 12}]})
        result = ext.create_routine(self.client, value)
        self.assertEqual(result.routine.id, "mock-routine-1")
        self.assertEqual([e.exercise_template_id for e in result.routine.exercises], ["BENCH", "CALF"])
        self.assertEqual(result.routine.folder_id, 4)
        self.assertEqual(result.routine.exercises[0].rest_seconds, 90)
        self.assertEqual(result.routine.exercises[0].sets[0].rep_range.start, 8)
        self.assertTrue(all(self.client.routines[k] == row for k, row in original.items()))

    def test_routine_invalid_template_prevents_post(self):
        value = deepcopy(ROUTINE)
        value["exercises"][0]["exercise_template_id"] = "UNKNOWN"
        with patch.object(self.client, "create_routine") as post, self.assertRaises(HevyError):
            ext.create_routine(self.client, value)
        post.assert_not_called()

    def test_malformed_routine_sets_strict_no_conversion(self):
        cases = [{"weight_kg": 10}, {"reps": "10"}, {"reps": True}, {"reps": -1},
                 {"reps": 3, "weight_kg": float("nan")}, {"reps": 3, "type": "other"},
                 {"rep_range": {"start": 12, "end": 8}}, {"reps": 10, "rep_range": {"start": 8, "end": 12}}]
        for row in cases:
            value = deepcopy(ROUTINE)
            value["exercises"][0]["sets"] = [row]
            with self.subTest(row=row), patch.object(self.client, "create_routine") as post, self.assertRaises(ValidationError):
                ext.create_routine(self.client, value)
            post.assert_not_called()
        for value in ({**ROUTINE, "title": " "}, {**ROUTINE, "exercises": []}):
            with self.assertRaises(ValidationError):
                ext.create_routine(self.client, value)

    def test_routine_single_envelope_id_confirmation_and_no_post_retry(self):
        saved = {"id": "r1", **ext.NewRoutine.model_validate(ROUTINE).model_dump()}
        with patch.object(self.client, "create_routine", return_value={"routine": [{"id": "r1"}]}) as post, \
             patch.object(self.client, "get_routine", return_value=saved):
            self.assertEqual(ext.create_routine(self.client, ROUTINE).routine.id, "r1")
        post.assert_called_once()
        with patch.object(self.client, "create_routine", return_value={"error": "fake-secret"}) as post, self.assertRaises(HevyError) as raised:
            ext.create_routine(self.client, ROUTINE)
        post.assert_called_once()
        self.assertNotIn("fake-secret", str(raised.exception))

    def test_workout_create_normalizes_single_resource_envelopes(self):
        model = CompletedWorkout.model_validate(INPUT)
        saved = {"id": "created", **model.model_dump()}
        # Compatibility fixtures, not a captured response from the user's POST.
        for response in (saved, {"workout": saved}, {"workout": [saved]}):
            with patch.object(self.client, "create_workout", return_value=response) as post:
                self.assertEqual(create_workout(self.client, model).workout.id, "created")
            post.assert_called_once()

    def test_workout_create_id_only_readback_and_uncertain_result_no_second_post(self):
        model = CompletedWorkout.model_validate(INPUT)
        saved = {"id": "created", **model.model_dump()}
        with patch.object(self.client, "create_workout", return_value={"workout": [{"id": "created"}]}) as post, \
             patch.object(self.client, "get_workout", return_value=saved) as read:
            self.assertEqual(create_workout(self.client, model).workout.id, "created")
        post.assert_called_once()
        read.assert_called_once_with("created")
        for response in ({"workout": []}, {"workout": [saved, saved]}, {"workout": {"id": "created"}}):
            with patch.object(self.client, "create_workout", return_value=response) as post, \
                 patch.object(self.client, "get_workout", side_effect=HevyError("Unavailable")), self.assertRaises(HevyError):
                create_workout(self.client, model)
            post.assert_called_once()
        with patch.object(self.client, "create_workout", side_effect=HevyError("Timeout")) as post, self.assertRaises(HevyError):
            create_workout(self.client, model)
        post.assert_called_once()

    def test_workout_update_preview_then_apply_preserves_structure_and_metrics(self):
        original = deepcopy(self.client.workouts["workout-1"])
        changes = [{"exercise_index": 0, "set_index": 1, "weight_kg": 55, "reps": 6}]
        preview = ext.update_workout(self.client, "workout-1", changes, True)
        self.assertFalse(preview.applied)
        self.assertEqual(self.client.workouts["workout-1"], original)
        result = ext.update_workout(self.client, "workout-1", changes, True, preview.revision_token)
        self.assertTrue(result.applied)
        self.assertEqual(result.workout.exercises[0].sets[0].weight_kg, 20)
        self.assertEqual(result.workout.exercises[0].sets[1].rpe, 8)
        self.assertEqual(result.workout.exercises[0].sets[1].weight_kg, 55)
        self.assertEqual(len(result.workout.exercises[0].sets), 2)
        self.assertTrue(self.client.workouts["workout-1"]["is_private"])
        self.assertEqual(self.client.workouts["workout-1"]["description"], "keep notes")

    def test_update_stale_token_changed_corrections_or_privacy_prevent_put(self):
        changes = [{"exercise_index": 0, "set_index": 0, "reps": 5}]
        token = ext.update_workout(self.client, "workout-1", changes, False).revision_token
        for corrections, privacy in ([{**changes[0], "reps": 6}], False), (changes, True):
            with patch.object(self.client, "update_workout") as put, self.assertRaises(SyncBlocked):
                ext.update_workout(self.client, "workout-1", corrections, privacy, token)
            put.assert_not_called()
        self.client.workouts["workout-1"]["title"] = "Changed elsewhere"
        with patch.object(self.client, "update_workout") as put, self.assertRaises(SyncBlocked):
            ext.update_workout(self.client, "workout-1", changes, False, token)
        put.assert_not_called()

    def test_update_race_duplicate_out_of_bounds_and_unknown_fields(self):
        changes = [{"exercise_index": 0, "set_index": 0, "reps": 5}]
        for rows in (changes*2, [{**changes[0], "set_index": 5}]):
            with self.assertRaises(SyncBlocked):
                ext.update_workout(self.client, "workout-1", rows, False)
        token = ext.update_workout(self.client, "workout-1", changes, False).revision_token
        altered = {**completed(), "title": "Race"}
        with patch.object(self.client, "get_workout", side_effect=[completed(), altered]), \
             patch.object(self.client, "update_workout") as put, self.assertRaises(SyncBlocked):
            ext.update_workout(self.client, "workout-1", changes, False, token)
        put.assert_not_called()
        self.client.workouts["workout-1"]["exercises"][0]["sets"][0]["future_metric"] = 7
        preview = ext.update_workout(self.client, "workout-1", changes, False)
        with patch.object(self.client, "update_workout") as put, self.assertRaises(HevyError):
            ext.update_workout(self.client, "workout-1", changes, False, preview.revision_token)
        put.assert_not_called()

    def test_update_api_failure_is_uncertain_not_retried(self):
        changes = [{"exercise_index": 0, "set_index": 0, "reps": 5}]
        preview = ext.update_workout(self.client, "workout-1", changes, False)
        with patch.object(self.client, "update_workout", side_effect=HevyError("Unavailable")) as put, self.assertRaises(HevyError):
            ext.update_workout(self.client, "workout-1", changes, False, preview.revision_token)
        put.assert_called_once()

    def test_clone_routine_original_unchanged(self):
        original = deepcopy(self.client.routines["routine-a"])
        result = ext.clone_routine(self.client, "routine-a", "Copy")
        self.assertNotEqual(result.routine.id, "routine-a")
        self.assertEqual(self.client.routines["routine-a"], original)
        self.assertEqual(len(result.routine.exercises), len(original["exercises"]))

    def test_workout_to_routine_preserves_order_targets_and_omits_rpe(self):
        original = deepcopy(self.client.workouts["workout-1"])
        result = ext.routine_from_workout(self.client, "workout-1", "From session", 60)
        self.assertEqual(result.routine.exercises[0].rest_seconds, 60)
        self.assertEqual([s.reps for s in result.routine.exercises[0].sets], [10, 5])
        self.assertNotIn("rpe", self.client.created_routines[0]["exercises"][0]["sets"][1])
        self.assertEqual(self.client.workouts["workout-1"], original)

    def test_statistics_volume_distinct_sessions_nulls_and_latest(self):
        second = completed()
        second.update(id="workout-2", start_time="2026-01-05T10:00:00Z")
        second["exercises"][0]["sets"] = [{"type": "normal", "weight_kg": 60, "reps": 4}, {"type": "normal", "weight_kg": None, "reps": 12}]
        second["exercises"].append(deepcopy(second["exercises"][0]))
        self.client.workouts["workout-2"] = second
        result = ext.statistics(self.client, START, END, "BENCH")
        row = result.exercises[0]
        self.assertEqual(row.workout_count, 2)
        self.assertEqual(row.highest_weight_kg, 60)
        self.assertEqual(row.highest_reps, 12)
        self.assertEqual(row.best_set_volume_kg_reps, 250)
        self.assertEqual(row.total_volume_kg_reps, 930)
        self.assertEqual(row.latest_workout_start_time, second["start_time"])
        self.assertEqual(len(row.latest_sets), 4)

    def test_partial_statistics_never_claim_complete(self):
        page = {"page": 1, "page_count": 2, "workouts": [completed()]}
        with patch.object(self.client, "list_workouts", return_value=page):
            result = ext.statistics(self.client, START, END, max_pages=1)
        self.assertFalse(result.scan_complete)
        self.assertEqual(result.next_page, 2)
        self.assertIn("Partial", result.definition)

    def test_no_delete_tools_or_client_methods(self):
        names = {t.name for t in asyncio.run(server.mcp.list_tools())}
        self.assertNotIn("hevy_delete_workout", names)
        self.assertNotIn("hevy_delete_routine", names)
        self.assertFalse(hasattr(HevyClient, "delete_workout"))

    def test_existing_eleven_tool_schemas_are_unchanged(self):
        import hashlib, json
        fixture = json.loads((Path(__file__).parent / "fixtures/existing_tool_schema_hashes.json").read_text(encoding="utf-8"))
        after = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
        self.assertEqual(len(fixture["tools"]), 11)
        for name, expected in fixture["tools"].items():
            tool = after[name]
            digest = hashlib.sha256(json.dumps({"input": tool.input_schema, "output": tool.output_schema}, sort_keys=True).encode()).hexdigest()
            self.assertEqual(digest, expected, name)

    def test_mcp_http_extensions_end_to_end_mock_only(self):
        import importlib, os
        from unittest.mock import AsyncMock
        from mcp.server.auth.provider import AccessToken
        from starlette.testclient import TestClient
        from app import build_app
        from tests.test_addon import TOKEN, HOST, HEADERS
        application, _ = build_app(TOKEN, HOST)
        headers = HEADERS
        with TestClient(application, base_url='http://' + HOST + ':8765') as transport, \
             patch.object(server, "_client", return_value=self.client):
            def call(name, arguments):
                response = transport.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                    "method": "tools/call", "params": {"name": name, "arguments": arguments}})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["result"].get("isError", False), response.json())
                return response.json()["result"]["structuredContent"]
            self.assertTrue(call("hevy_search_exercises", {"query": "incline"})["scan_complete"])
            self.assertEqual(call("hevy_get_exercise_template", {"exercise_template_id": "BENCH"})["id"], "BENCH")
            self.assertEqual(call("hevy_create_routine", {"routine": ROUTINE})["routine"]["id"], "mock-routine-1")
            arguments = {"workout_id": "workout-1", "is_private": True,
                         "corrections": [{"exercise_index": 0, "set_index": 1, "reps": 6}]}
            preview = call("hevy_update_workout", arguments)
            self.assertFalse(preview["applied"])
            self.assertTrue(call("hevy_update_workout", {**arguments, "expected_revision_token": preview["revision_token"]})["applied"])
            self.assertTrue(call("hevy_get_personal_records", {"start_date": START, "end_date": END})["scan_complete"])
            self.assertEqual(call("hevy_get_exercise_stats", {"exercise_template_id": "BENCH", "start_date": START, "end_date": END})["exercises"][0]["workout_count"], 1)
            self.assertEqual(call("hevy_clone_routine", {"routine_id": "routine-a", "title": "Copy"})["routine"]["title"], "Copy")
            self.assertEqual(call("hevy_create_routine_from_workout", {"workout_id": "workout-1", "title": "From"})["routine"]["title"], "From")

    def test_empty_exercise_stats_have_zero_counts_and_no_invented_records(self):
        self.client.workouts.clear()
        result = ext.statistics(self.client, START, END, "BENCH")
        self.assertTrue(result.scan_complete)
        row = result.exercises[0]
        self.assertEqual(row.workout_count, 0)
        self.assertEqual(row.total_volume_kg_reps, 0)
        self.assertIsNone(row.highest_weight_kg)
        self.assertIsNone(row.latest_workout_start_time)

    def test_clone_unknown_settings_blocked_without_post(self):
        self.client.routines["routine-a"]["future_setting"] = "preserve-me"
        with patch.object(self.client, "create_routine") as post, self.assertRaises(HevyError):
            ext.clone_routine(self.client, "routine-a", "Copy")
        post.assert_not_called()

    def test_stdio_process_registers_new_tools_in_mock_mode(self):
        import os, sys
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async def check():
            parameters = StdioServerParameters(command=sys.executable, args=["-B", "tests/offline_stdio.py"],
                cwd=str(Path(__file__).resolve().parents[1]),
                env={**os.environ, "HEVY_MOCK": "1", "HEVY_MOCK_FILE": str(Path(__file__).parent / "fixtures/routines.json"),
                     "HEVY_MCP_TRANSPORT": "stdio"})
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual(len(tools.tools), 19)
                    result = await session.call_tool("hevy_search_exercises", {"query": "BENCH"})
                    self.assertFalse(result.is_error)
        asyncio.run(check())

    def test_new_tool_api_failure_and_cleanup_never_echo_secrets(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        from urllib.error import HTTPError
        secret = "FAKE-SECRET-NEVER-LOG"
        body = io.BytesIO(("{\"error\":\""+secret+"\"}").encode())
        error = HTTPError("https://api.hevyapp.com/v1/exercise_templates/BENCH", 401, secret, {}, body)
        output = io.StringIO()
        with patch.object(server, "_client", return_value=HevyClient(secret)), \
             patch("hevy_mcp.client.urlopen", side_effect=error), redirect_stdout(output), redirect_stderr(output), \
             self.assertRaises(HevyError) as raised:
            server.hevy_get_exercise_template("BENCH")
        self.assertNotIn(secret, output.getvalue()+str(raised.exception))
        self.assertTrue(body.closed)

    def test_create_workout_readback_wrong_id_never_confirms_or_reposts(self):
        model = CompletedWorkout.model_validate(INPUT)
        wrong = {"id": "other", **model.model_dump()}
        with patch.object(self.client, "create_workout", return_value={"id": "created"}) as post, \
             patch.object(self.client, "get_workout", return_value=wrong), self.assertRaises(HevyError):
            create_workout(self.client, model)
        post.assert_called_once()
