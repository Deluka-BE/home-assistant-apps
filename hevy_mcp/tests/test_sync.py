from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from hevy_mcp.client import HevyClient, MockHevyClient
from hevy_mcp.errors import HevyError, SyncBlocked
from hevy_mcp.sync import apply, plan_sync, preview

FIXTURE = Path(__file__).parent / "fixtures" / "routines.json"
NAMES = ("Routine A", "Routine B", "Full Workout")


class SyncTests(TestCase):
    def setUp(self):
        self.client = MockHevyClient(FIXTURE)
        self.a = self.client.get_routine("routine-a")
        self.b = self.client.get_routine("routine-b")
        self.full = self.client.get_routine("full")

    def test_match_by_id_and_preserve_position_and_full_only(self):
        plan = plan_sync(self.a, self.b, self.full)
        self.assertTrue(plan["can_apply"])
        self.assertEqual([row["exercise_template_id"] for row in plan["changes"]], ["BENCH", "SQUAT"])
        self.assertEqual(plan["source_only_exercise_ids"], ["AONLY"])
        self.assertEqual(plan["preserved_full_only"][0]["exercise_template_id"], "FULLONLY")
        result = apply(self.client, NAMES, plan["preview_token"])
        updated = result["updated_routine"]
        self.assertEqual([x["exercise_template_id"] for x in updated["exercises"]], ["BENCH", "SQUAT", "FULLONLY"])
        self.assertEqual(updated["exercises"][0]["rest_seconds"], 180)
        self.assertEqual(updated["exercises"][2]["sets"][0]["weight_kg"], 10)
        self.assertEqual(updated["exercises"][2]["sets"][0]["reps"], 12)

    def test_changed_weights_and_reps_in_diff(self):
        changes = plan_sync(self.a, self.b, self.full)["changes"]
        bench = changes[0]
        self.assertEqual((bench["old"][0]["weight_kg"], bench["old"][0]["reps"]), (60, 8))
        self.assertEqual((bench["new"][0]["weight_kg"], bench["new"][0]["reps"]), (70, 6))
        self.assertEqual(bench["source"], "B")

    def test_get_without_routine_notes_omits_notes_from_put(self):
        for routine in (self.a, self.b, self.full):
            routine.pop("notes")
            self.client.routines[routine["id"]] = deepcopy(routine)
        plan = plan_sync(self.a, self.b, self.full)
        self.assertTrue(plan["can_apply"])
        self.assertEqual(plan["blockers"], [])
        self.assertNotIn("notes", plan["_payload"]["routine"])
        self.assertEqual(plan["_payload"]["routine"]["exercises"][0]["notes"], "Keep exercise note")
        with patch.object(self.client, "update_routine", return_value={}) as update:
            apply(self.client, NAMES, plan["preview_token"])
        update.assert_called_once_with("full", plan["_payload"])
        self.assertNotIn("notes", self.full)

    def test_present_routine_notes_are_preserved(self):
        for notes in ("Keep this note", "", None):
            with self.subTest(notes=notes):
                self.full["notes"] = notes
                plan = plan_sync(self.a, self.b, self.full)
                self.assertTrue(plan["can_apply"])
                self.assertIn("notes", plan["_payload"]["routine"])
                self.assertEqual(plan["_payload"]["routine"]["notes"], notes)

    def test_get_without_notes_preserves_stair_machine_metrics(self):
        self.full.pop("notes")
        stair = self.full["exercises"][-1]
        stair.update(title="Stair Machine", exercise_template_id="STAIR_MACHINE")
        stair["sets"][0].update(weight_kg=None, reps=None, duration_seconds=840, custom_metric=42)
        original = deepcopy(stair)
        plan = plan_sync(self.a, self.b, self.full)
        self.assertTrue(plan["can_apply"])
        preserved = plan["_payload"]["routine"]["exercises"][-1]
        self.assertEqual(preserved["exercise_template_id"], "STAIR_MACHINE")
        self.assertEqual(preserved["sets"][0]["duration_seconds"], 840)
        self.assertEqual(preserved["sets"][0]["custom_metric"], 42)
        self.assertEqual(stair, original)

    def test_get_without_notes_still_blocks_unsafe_fields(self):
        self.full.pop("notes")
        for missing in ("folder_id",):
            with self.subTest(missing=missing):
                destination = deepcopy(self.full)
                destination.pop(missing)
                plan = plan_sync(self.a, self.b, destination)
                self.assertFalse(plan["can_apply"])
                self.assertIsNone(plan["_payload"])
                self.assertIn("omitted routine settings", plan["blockers"][0])
        destination = deepcopy(self.full)
        destination["exercises"][-1]["sets"][0]["unknown_metric"] = 42
        plan = plan_sync(self.a, self.b, destination)
        self.assertFalse(plan["can_apply"])
        self.assertIsNone(plan["_payload"])
        self.assertIn("unrecognized settings", plan["blockers"][0])

    def test_missing_set_keys_report_safe_positions_and_sorted_names(self):
        for missing in (
            ("type",),
            ("weight_kg",),
            ("reps",),
            ("distance_meters",),
            ("duration_seconds",),
            ("custom_metric",),
            ("weight_kg", "reps"),
            ("weight_kg", "rep_range", "reps", "distance_meters"),
        ):
            with self.subTest(missing=missing):
                destination = deepcopy(self.full)
                stair = destination["exercises"][-1]
                stair.update(title="Private exercise title: secret-test-key", exercise_template_id="STAIR_MACHINE")
                stair["index"] = 91  # Positions must come from array order, not upstream indices.
                stair["sets"][0].update(weight_kg=None, reps=None, duration_seconds=840, custom_metric=42)
                stair["sets"].append(deepcopy(stair["sets"][0]))
                stair["sets"][1]["index"] = 73
                for key in missing:
                    stair["sets"][1].pop(key)
                original = deepcopy(destination)
                plan = plan_sync(self.a, self.b, destination)
                self.assertFalse(plan["can_apply"])
                self.assertIsNone(plan["_payload"])
                self.assertEqual(plan["blockers"], [
                    "Hevy omitted set settings needed for a safe PUT "
                    "at exercise position 3, set position 2 (1-based): "
                    f"{', '.join(sorted(set(missing) - {'rep_range'}))}; update blocked."
                ])
                self.assertEqual(destination, original)
                self.client.routines["full"] = destination
                with patch.object(self.client, "update_routine") as update:
                    with self.assertRaises(SyncBlocked):
                        apply(self.client, NAMES, plan["preview_token"])
                update.assert_not_called()

    def test_missing_rep_range_on_unchanged_matched_and_full_only_sets(self):
        self.full["exercises"][0]["sets"] = deepcopy(self.b["exercises"][0]["sets"])
        for position in (0, 2):
            self.full["exercises"][position]["sets"][0].pop("rep_range")
        original = deepcopy(self.full)
        self.client.routines["full"] = deepcopy(self.full)
        with patch("hevy_mcp.client.urlopen", side_effect=AssertionError("External request forbidden")) as network:
            plan = plan_sync(self.a, self.b, self.full)
            self.assertTrue(plan["can_apply"])
            self.assertEqual(plan["blockers"], [])
            self.assertEqual([row["exercise_template_id"] for row in plan["changes"]], ["SQUAT"])
            for position in (0, 2):
                payload_set = plan["_payload"]["routine"]["exercises"][position]["sets"][0]
                self.assertNotIn("rep_range", payload_set)
                expected = deepcopy(original["exercises"][position]["sets"][0])
                expected.pop("index")
                expected.pop("rpe")
                expected.pop("custom_metric")
                self.assertEqual(payload_set, expected)
            with patch.object(self.client, "update_routine", return_value={}) as update:
                apply(self.client, NAMES, plan["preview_token"])
            update.assert_called_once_with("full", plan["_payload"])
        network.assert_not_called()
        self.assertEqual(self.full, original)

    def test_populated_rep_ranges_are_preserved_in_put(self):
        self.b["exercises"][0]["sets"][0].update(reps=None, rep_range={"start": 6, "end": 8})
        self.full["exercises"][-1]["sets"][0].update(reps=None, rep_range={"start": 10, "end": 12})
        for routine in (self.a, self.b, self.full):
            self.client.routines[routine["id"]] = deepcopy(routine)
        with patch("hevy_mcp.client.urlopen", side_effect=AssertionError("External request forbidden")) as network:
            plan = plan_sync(self.a, self.b, self.full)
            self.assertTrue(plan["can_apply"])
            exercises = plan["_payload"]["routine"]["exercises"]
            self.assertEqual(exercises[0]["sets"][0]["rep_range"], {"start": 6, "end": 8})
            self.assertEqual(exercises[-1]["sets"][0]["rep_range"], {"start": 10, "end": 12})
            with patch.object(self.client, "update_routine", return_value={}) as update:
                apply(self.client, NAMES, plan["preview_token"])
            update.assert_called_once_with("full", plan["_payload"])
        network.assert_not_called()

    def test_set_safety_checks_and_superset_preservation_remain_intact(self):
        self.full["exercises"][0]["superset_id"] = 7
        plan = plan_sync(self.a, self.b, self.full)
        self.assertTrue(plan["can_apply"])
        self.assertEqual(plan["_payload"]["routine"]["exercises"][0]["superset_id"], 7)
        for field, value, blocker in (
            ("rpe", 8, "RPE values"),
            ("unknown_metric", "private payload value", "unrecognized settings"),
        ):
            with self.subTest(field=field):
                destination = deepcopy(self.full)
                destination["exercises"][-1]["sets"][0][field] = value
                plan = plan_sync(self.a, self.b, destination)
                self.assertFalse(plan["can_apply"])
                self.assertIsNone(plan["_payload"])
                self.assertIn(blocker, plan["blockers"][0])
                self.assertNotIn(str(value), plan["blockers"][0])

    def test_missing_exercise_notes_still_blocks(self):
        self.full.pop("notes")
        self.full["exercises"][0].pop("notes")
        plan = plan_sync(self.a, self.b, self.full)
        self.assertFalse(plan["can_apply"])
        self.assertIsNone(plan["_payload"])
        self.assertIn("omitted exercise settings", plan["blockers"][0])

    def test_names_do_not_override_template_id_matching(self):
        self.a["exercises"][0]["title"] = "Different squat label"
        self.assertIn("SQUAT", [row["exercise_template_id"] for row in plan_sync(self.a, self.b, self.full)["changes"]])

    def test_conflicting_sources_block_write(self):
        self.b["exercises"].append(deepcopy(self.a["exercises"][0]))
        self.b["exercises"][-1]["sets"][0]["weight_kg"] = 110
        plan = plan_sync(self.a, self.b, self.full)
        self.assertFalse(plan["can_apply"])
        self.assertEqual(plan["conflicts"][0]["exercise_template_id"], "SQUAT")

    def test_duplicate_exercises_block(self):
        self.full["exercises"].append(deepcopy(self.full["exercises"][0]))
        with self.assertRaises(SyncBlocked):
            plan_sync(self.a, self.b, self.full)

    def test_set_count_mismatch_blocks_matching_exercise(self):
        self.a["exercises"][0]["sets"].append(deepcopy(self.a["exercises"][0]["sets"][0]))
        plan = plan_sync(self.a, self.b, self.full)
        self.assertFalse(plan["can_apply"])
        self.assertEqual(plan["conflicts"][0]["exercise_template_id"], "SQUAT")

    def test_stale_preview_blocks_and_never_updates_sources(self):
        plan = preview(self.client, NAMES)
        self.client.routines["routine-a"]["exercises"][0]["sets"][0]["weight_kg"] = 105
        with self.assertRaises(SyncBlocked):
            apply(self.client, NAMES, plan["preview_token"])
        self.assertEqual(self.client.get_routine("full"), self.full)

    def test_apply_only_writes_destination(self):
        calls = []
        original = self.client.update_routine

        def record(routine_id, payload):
            calls.append(routine_id)
            return original(routine_id, payload)

        self.client.update_routine = record
        token = preview(self.client, NAMES)["preview_token"]
        apply(self.client, NAMES, token)
        self.assertEqual(calls, ["full"])
        self.assertEqual(self.client.get_routine("routine-a"), self.a)
        self.assertEqual(self.client.get_routine("routine-b"), self.b)

    def test_unknown_settings_and_missing_timer_block(self):
        self.full["exercises"][0].pop("rest_seconds")
        self.assertFalse(plan_sync(self.a, self.b, self.full)["can_apply"])
        self.full["exercises"][0]["rest_seconds"] = 180
        self.full["new_api_field"] = "unknown"
        self.assertFalse(plan_sync(self.a, self.b, self.full)["can_apply"])

    def test_rate_limit_error_does_not_leak_key(self):
        client = HevyClient("secret-test-key")
        error = HTTPError("https://api.hevyapp.com/v1/routines", 429, "rate limit", {}, None)
        with patch("hevy_mcp.client.urlopen", side_effect=error):
            with self.assertRaises(HevyError) as context:
                client.list_routines()
        self.assertIn("rate limit", str(context.exception))
        self.assertNotIn("secret-test-key", str(context.exception))

    def test_server_error_is_safe_and_has_status(self):
        client = HevyClient("secret-test-key")
        error = HTTPError("https://api.hevyapp.com/v1/routines", 500, "server", {}, None)
        with patch("hevy_mcp.client.urlopen", side_effect=error):
            with self.assertRaises(HevyError) as context:
                client.list_routines()
        self.assertIn("500", str(context.exception))
        self.assertNotIn("secret-test-key", str(context.exception))
