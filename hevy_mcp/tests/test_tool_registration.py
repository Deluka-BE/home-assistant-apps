import asyncio
import importlib
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from hevy_mcp import server
from hevy_mcp.client import MockHevyClient
from hevy_mcp.models import RoutineInput
from hevy_mcp.errors import SyncBlocked
from hevy_mcp.client import HevyClient
from tests.test_history import workout, START, END

ROUTINE_TOOLS = {"hevy_list_routines", "hevy_get_routine", "hevy_get_named_routines",
                 "hevy_preview_full_sync", "hevy_apply_full_sync", "hevy_update_routine"}
CREATE_TOOLS = {"hevy_create_workout", "hevy_create_routine", "hevy_update_workout", "hevy_clone_routine", "hevy_create_routine_from_workout"}
EXTENSION_READ_TOOLS = {"hevy_search_exercises", "hevy_get_exercise_template", "hevy_get_personal_records", "hevy_get_exercise_stats"}
HISTORY_TOOLS = {"hevy_list_workouts", "hevy_get_workouts_by_date", "hevy_get_workout", "hevy_get_exercise_history"}


class RegistrationTests(TestCase):
    def test_all_four_history_handlers_use_read_client(self):
        client = HevyClient("test-only-key")
        responses = [{"page": 1, "page_count": 1, "workouts": [workout()]},
                     {"page": 1, "page_count": 1, "workouts": [workout()]},
                     {"workout": workout()}, {"exercise_history": []}]
        with patch.object(server, "_client", return_value=client), patch.object(client, "_request", side_effect=responses) as request:
            self.assertEqual(server.hevy_list_workouts().workouts[0].id, "w1")
            self.assertTrue(server.hevy_get_workouts_by_date(START, END).scan_complete)
            self.assertEqual(server.hevy_get_workout("w1").workout.id, "w1")
            self.assertEqual(server.hevy_get_exercise_history("BENCH", START, END).exercise_history, [])
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))

    def test_both_transports_register_all_tools(self):
        from app import build_app
        from tests.test_addon import TOKEN, HOST
        _, standalone = build_app(TOKEN, HOST)
        for registry in (server.mcp, standalone):
            tools = asyncio.run(registry.list_tools())
            self.assertEqual({t.name for t in tools}, ROUTINE_TOOLS | HISTORY_TOOLS | CREATE_TOOLS | EXTENSION_READ_TOOLS)
            for tool in tools:
                if tool.name in HISTORY_TOOLS:
                    self.assertTrue(tool.annotations.read_only_hint)
                    self.assertFalse(tool.annotations.destructive_hint)
                    self.assertIsNotNone(tool.output_schema)

    def test_all_six_routine_handlers_still_function(self):
        client = MockHevyClient(Path(__file__).parent / "fixtures/routines.json")
        for routine in client.routines.values():
            for index, exercise in enumerate(routine["exercises"]):
                exercise.update(index=index, title=exercise["exercise_template_id"])
                for set_index, row in enumerate(exercise["sets"]):
                    row.update(index=set_index, rpe=None, custom_metric=None)
        names = {"routine_a_name": "Routine A", "routine_b_name": "Routine B", "full_workout_name": "Full Workout"}
        with patch.object(server, "_client", return_value=client):
            self.assertEqual(len(server.hevy_list_routines().routines), 3)
            self.assertEqual(server.hevy_get_named_routines(**names).routine_a.id, "routine-a")
            preview = server.hevy_preview_full_sync(**names)
            self.assertTrue(server.hevy_apply_full_sync(preview.preview_token, **names).applied)
            # The simple mock stores PUT fields only; simulate Hevy's richer GET response.
            for index, exercise in enumerate(client.routines["full"]["exercises"]):
                exercise.update(index=index, title=exercise["exercise_template_id"])
                for set_index, row in enumerate(exercise["sets"]):
                    row.update(index=set_index, rpe=None, custom_metric=None)
            detail = server.hevy_get_routine("full")
            submitted = RoutineInput.model_validate(detail.routine.model_dump())
            submitted.exercises[0].sets[0].reps = 7
            self.assertTrue(server.hevy_update_routine("full", detail.revision_token, submitted).updated)
            self.assertEqual(client.get_routine("full")["exercises"][0]["sets"][0]["reps"], 7)
            with self.assertRaises(SyncBlocked):
                server.hevy_update_routine("full", detail.revision_token, submitted)
