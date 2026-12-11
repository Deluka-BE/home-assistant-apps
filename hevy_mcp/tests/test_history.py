from unittest import TestCase
from unittest.mock import patch

from hevy_mcp.client import HevyClient
from hevy_mcp.errors import HevyError, SchemaError
from hevy_mcp.providers.hevy import history
from hevy_mcp.providers.hevy.history_models import Workout

START, END = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"


def workout(identifier="w1", date="2026-01-15T10:00:00Z"):
    return {"id": identifier, "title": "Session", "start_time": date, "exercises": [
        {"exercise_template_id": "BENCH", "title": "Bench", "sets": [
            {"type": "normal", "weight_kg": 70, "reps": 8, "distance_meters": None,
             "duration_seconds": 30, "custom_metric": 12, "future_metric": 4}]}]}


class HistoryTests(TestCase):
    def setUp(self):
        self.client = HevyClient("test-only-key")

    def test_requests_are_get_bounded_and_url_encoded(self):
        responses = [{"page": 2, "page_count": 3, "workouts": [workout()]},
                     workout(), {"workout": workout()}, {"exercise_history": []}]
        with patch.object(self.client, "_request", side_effect=responses) as request:
            self.client.list_workouts(2, 5)
            self.client.get_workout("id/with space")
            self.client.get_workout("id")
            self.client.get_exercise_history("id/x", START, END)
        self.assertTrue(all(call.args[0] == "GET" and len(call.args) == 2 for call in request.call_args_list))
        self.assertIn("page=2&pageSize=5", request.call_args_list[0].args[1])
        self.assertIn("id%2Fwith%20space", request.call_args_list[1].args[1])
        self.assertNotIn("page=", request.call_args_list[3].args[1])

    def test_invalid_query_rejected_before_network(self):
        with patch.object(self.client, "_request") as request:
            for page, size in [(0, 5), (1, 11), (True, 5)]:
                with self.assertRaises(HevyError):
                    self.client.list_workouts(page, size)
            for start, end in [(END, START), ("2026-01-01", END), ("bad", END)]:
                with self.assertRaises(HevyError):
                    history.workouts_by_date(self.client, start, end)
            with self.assertRaises(HevyError):
                history.workouts_by_date(self.client, START, END, max_pages=21)
            request.assert_not_called()

    def test_invalid_page_envelopes(self):
        for data in [{"page": 2, "page_count": 2, "workouts": []},
                     {"page": 1, "page_count": True, "workouts": []},
                     {"page": 1, "page_count": 1, "workouts": []},
                     {"page": 1, "page_count": 0, "workouts": [workout()]}]:
            with patch.object(self.client, "_request", return_value=data):
                with self.assertRaises(SchemaError):
                    self.client.list_workouts()

    def test_empty_and_final_page(self):
        with patch.object(self.client, "_request", return_value={"page": 1, "page_count": 0, "workouts": []}):
            result = history.workouts_by_date(self.client, START, END)
        self.assertTrue(result.scan_complete)
        self.assertEqual(result.pages_scanned, 1)
        self.assertIsNone(result.next_page)

    def test_budget_and_unordered_pages(self):
        pages = [{"page": 1, "page_count": 3, "workouts": [workout("old", "2020-01-01T00:00:00Z")]},
                 {"page": 2, "page_count": 3, "workouts": [workout("match")]},
                 {"page": 3, "page_count": 3, "workouts": [workout("future", "2030-01-01T00:00:00Z")]}]
        with patch.object(self.client, "_request", side_effect=pages) as request:
            result = history.workouts_by_date(self.client, START, END, max_pages=2)
        self.assertEqual(request.call_count, 2)
        self.assertEqual([w.id for w in result.workouts], ["match"])
        self.assertFalse(result.scan_complete)
        self.assertEqual(result.next_page, 3)

    def test_boundaries_timezone_and_continuation(self):
        rows = [workout("start", START), workout("end", END),
                workout("offset", "2026-01-01T01:00:00+01:00")]
        with patch.object(self.client, "_request", return_value={"page": 3, "page_count": 3, "workouts": rows}):
            result = history.workouts_by_date(self.client, START, END, start_page=3)
        self.assertEqual([w.id for w in result.workouts], ["start", "offset"])
        self.assertTrue(result.scan_complete)

    def test_repeated_workouts_fail(self):
        with patch.object(self.client, "_request", side_effect=[
            {"page": 1, "page_count": 2, "workouts": [workout()]},
            {"page": 2, "page_count": 2, "workouts": [workout()]}]):
            with self.assertRaises(SchemaError):
                history.workouts_by_date(self.client, START, END)

    def test_changing_page_count_fails_instead_of_claiming_complete(self):
        with patch.object(self.client, "_request", side_effect=[
            {"page": 1, "page_count": 3, "workouts": [workout("a")]},
            {"page": 2, "page_count": 2, "workouts": [workout("b")]}]):
            with self.assertRaises(SchemaError):
                history.workouts_by_date(self.client, START, END)

    def test_metrics_and_extra_fields_are_retained(self):
        row = Workout.model_validate(workout()).model_dump()
        metrics = row["exercises"][0]["sets"][0]
        self.assertEqual(metrics["future_metric"], 4)
        self.assertEqual(metrics["custom_metric"], 12)
        self.assertIsNone(metrics["distance_meters"])
        self.assertEqual(metrics["duration_seconds"], 30)

    def test_exercise_history_period_and_identity(self):
        entry = {"workout_id": "w", "workout_title": "Session", "workout_start_time": START,
                 "exercise_template_id": "BENCH", "weight_kg": None, "reps": 10,
                 "set_type": "warmup", "custom_metric": 20}
        end_entry = {**entry, "workout_start_time": END}
        with patch.object(self.client, "_request", return_value={"exercise_history": [entry, end_entry]}):
            result = history.exercise_history(self.client, "BENCH", START, END)
        self.assertEqual(len(result.exercise_history), 1)
        self.assertIsNone(result.exercise_history[0].weight_kg)
        self.assertFalse(result.pagination_supported)
        with patch.object(self.client, "_request", return_value={"exercise_history": [entry]}):
            with self.assertRaises(SchemaError):
                history.exercise_history(self.client, "OTHER", START, END)

    def test_invalid_exercise_response(self):
        with patch.object(self.client, "_request", return_value={"exercise_history": None}):
            with self.assertRaises(SchemaError):
                self.client.get_exercise_history("BENCH", START, END)
