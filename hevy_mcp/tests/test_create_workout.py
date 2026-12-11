import asyncio
import copy
import importlib
import io
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError

from mcp.server.auth.provider import AccessToken
from pydantic import ValidationError
from starlette.testclient import TestClient

from hevy_mcp import server
from hevy_mcp.client import HevyClient, MockHevyClient
from hevy_mcp.errors import HevyError
from hevy_mcp.providers.hevy.workout_create import CompletedWorkout
from app import build_app
from tests.test_addon import TOKEN, HOST, HEADERS

INPUT = {"title": "MCP test workout", "start_time": "2026-09-26T12:00:00Z",
         "end_time": "2026-09-26T12:01:00Z", "exercises": [
             {"exercise_template_id": "D04AC939", "sets": [
                 {"weight_kg": 5, "reps": 3, "type": "warmup"},
                 {"weight_kg": 7.5, "reps": 2}]}]}


class CreateWorkoutTests(TestCase):
    def mock_client(self):
        return MockHevyClient(Path(__file__).parent / "fixtures/routines.json")

    def test_one_exercise_multiple_sets_preserves_order_and_does_not_change_routines(self):
        client = self.mock_client()
        before = copy.deepcopy(client.routines)
        with patch.object(server, "_client", return_value=client):
            result = server.hevy_create_workout(**INPUT)
        self.assertEqual(result.workout.id, "mock-workout-1")
        self.assertEqual([row.weight_kg for row in result.workout.exercises[0].sets], [5, 7.5])
        self.assertEqual([row.type for row in result.workout.exercises[0].sets], ["warmup", "normal"])
        self.assertEqual(client.routines, before)

    def test_multiple_exercises_preserve_order_in_official_post_body(self):
        value = copy.deepcopy(INPUT)
        value["exercises"].append({"exercise_template_id": "05293BCA", "sets": [{"weight_kg": 0, "reps": 0, "type": "failure"}]})
        expected = CompletedWorkout.model_validate(value).model_dump()
        client = HevyClient("FAKE-KEY")
        with patch.object(server, "_client", return_value=client), \
             patch.object(client, "_request", return_value={"id": "created-id", **expected}) as request:
            result = server.hevy_create_workout(**value)
        request.assert_called_once_with("POST", "/v1/workouts", {"workout": expected})
        self.assertEqual([row.exercise_template_id for row in result.workout.exercises], ["D04AC939", "05293BCA"])

    def test_missing_or_blank_title(self):
        for title in (None, "", "   "):
            value = {**INPUT, "title": title}
            with patch.object(server, "_client") as client, self.assertRaises(HevyError):
                server.hevy_create_workout(**value)
            client.assert_not_called()
        with self.assertRaises(ValidationError):
            CompletedWorkout.model_validate({key: value for key, value in INPUT.items() if key != "title"})

    def test_missing_invalid_template_id(self):
        for template in (None, "", " ", "bad id", "id\n"):
            value = copy.deepcopy(INPUT)
            if template is None:
                del value["exercises"][0]["exercise_template_id"]
            else:
                value["exercises"][0]["exercise_template_id"] = template
            with patch.object(server, "_client") as client, self.assertRaises(HevyError):
                server.hevy_create_workout(**value)
            client.assert_not_called()

    def test_empty_exercises(self):
        with patch.object(server, "_client") as client, self.assertRaises(HevyError):
            server.hevy_create_workout(**{**INPUT, "exercises": []})
        client.assert_not_called()

    def test_exercise_without_sets(self):
        value = copy.deepcopy(INPUT)
        value["exercises"][0]["sets"] = []
        with patch.object(server, "_client") as client, self.assertRaises(HevyError):
            server.hevy_create_workout(**value)
        client.assert_not_called()

    def test_invalid_reps_weights_and_set_types(self):
        cases = [("reps", v) for v in (-1, 2.5, True, "3", None)] + [
            ("weight_kg", v) for v in (-1, float("inf"), float("nan"), True, "5", None)] + [("type", "other")]
        for field, invalid in cases:
            value = copy.deepcopy(INPUT)
            value["exercises"][0]["sets"][0][field] = invalid
            with self.subTest(field=field, invalid=invalid), patch.object(server, "_client") as client, self.assertRaises(HevyError):
                server.hevy_create_workout(**value)
            client.assert_not_called()

    def test_timestamps_normalize_timezone_and_reject_invalid_or_reversed_times(self):
        value = {**INPUT, "start_time": "2026-09-26T14:00:00+02:00"}
        self.assertEqual(CompletedWorkout.model_validate(value).start_time, INPUT["start_time"])
        for invalid in ("2026-09-26", "2026-09-26T12:00:00+00:60", "2026-09-26T12:00:00", "2026-02-30T12:00:00Z", 123, "2026-09-26T13:00:00Z"):
            with self.assertRaises(ValidationError):
                CompletedWorkout.model_validate({**INPUT, "start_time": invalid})

    def test_api_error_and_changed_response_do_not_expose_credentials_or_response_body(self):
        client = HevyClient("FAKE-KEY-NEVER-LOG")
        for status in (400, 401, 403, 429, 500):
            error = HTTPError("https://api.hevyapp.com/v1/workouts", status, "FAKE-KEY-NEVER-LOG", {}, io.BytesIO(b'{"error":"FAKE-KEY-NEVER-LOG"}'))
            with patch.object(server, "_client", return_value=client), \
                 patch("hevy_mcp.client.urlopen", side_effect=error), self.assertRaises(HevyError) as raised:
                server.hevy_create_workout(**INPUT)
            error.close()
            self.assertNotIn("FAKE-KEY", str(raised.exception))
            self.assertIn("check Hevy", str(raised.exception))
        with patch.object(server, "_client", return_value=client), \
             patch.object(client, "_request", return_value={"error": "FAKE-KEY-NEVER-LOG"}), self.assertRaises(HevyError) as raised:
            server.hevy_create_workout(**INPUT)
        self.assertNotIn("FAKE-KEY", str(raised.exception))

    def test_actual_http_request_uses_existing_api_key_header_and_exact_route(self):
        client = HevyClient("FAKE-KEY")
        row = {"id": "created-id", **CompletedWorkout.model_validate(INPUT).model_dump()}
        with patch.object(server, "_client", return_value=client), patch("hevy_mcp.client.urlopen") as request:
            request.return_value.__enter__.return_value = io.BytesIO(json.dumps(row).encode())
            server.hevy_create_workout(**INPUT)
        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, "https://api.hevyapp.com/v1/workouts")
        self.assertEqual(sent.get_method(), "POST")
        self.assertEqual(sent.get_header("Api-key"), "FAKE-KEY")
        self.assertNotIn("FAKE-KEY", sent.data.decode())

    def test_mcp_http_end_to_end_small_workout_and_safe_api_error(self):
        application, registry = build_app(TOKEN, HOST)
        headers = HEADERS
        client = self.mock_client()
        with TestClient(application, base_url='http://' + HOST + ':8765') as transport, \
             patch.object(server, "_client", return_value=client):
            response = transport.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                "method": "tools/call", "params": {"name": "hevy_create_workout", "arguments": INPUT}})
            self.assertEqual(response.status_code, 200)
            result = response.json()["result"]
            self.assertFalse(result.get("isError", False))
            self.assertEqual(result["structuredContent"]["workout"]["id"], "mock-workout-1")
            self.assertEqual(len(client.created_workouts), 1)
            error = HTTPError("https://api.hevyapp.com/v1/workouts", 400, "FAKE-SECRET-NEVER-LOG", {},
                              io.BytesIO(b'{"error":"FAKE-SECRET-NEVER-LOG"}'))
            try:
                with patch.object(server, "_client", return_value=HevyClient("FAKE-SECRET-NEVER-LOG")), \
                     patch("hevy_mcp.client.urlopen", side_effect=error), self.assertLogs(level="INFO") as logs:
                    failed = transport.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2,
                        "method": "tools/call", "params": {"name": "hevy_create_workout", "arguments": INPUT}})
                self.assertTrue(failed.json()["result"]["isError"])
                self.assertIn("HTTP 400", str(failed.json()))
                self.assertIn("check Hevy", str(failed.json()))
                self.assertNotIn("FAKE-SECRET", str(failed.json()))
                self.assertNotIn("FAKE-SECRET", "\n".join(logs.output))
            finally:
                error.close()
        registered = next(tool for tool in asyncio.run(registry.list_tools()) if tool.name == "hevy_create_workout")
        self.assertFalse(registered.annotations.read_only_hint)
        self.assertIn("WRITE", registered.description)
        self.assertIsNotNone(registered.output_schema)

    def test_validation_does_not_echo_sensitive_values_or_unknown_field_names(self):
        value = copy.deepcopy(INPUT)
        value["exercises"][0]["FAKE-SECRET-NEVER-LOG"] = "FAKE-SECRET-NEVER-LOG"
        with patch.object(server, "_client") as client, self.assertRaises(HevyError) as raised:
            server.hevy_create_workout(**value)
        client.assert_not_called()
        self.assertNotIn("FAKE-SECRET", str(raised.exception))
        self.assertIn("unknown_field", str(raised.exception))
