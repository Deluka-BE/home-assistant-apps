"""ChatGPT-compatible MCP tools. Writes occur only in explicitly named tools."""

from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache
from typing import Annotated
from pydantic import Field, ValidationError

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from mcp.server.mcpserver.exceptions import ToolError

from .client import HevyClient, MockHevyClient
from .errors import HevyError, SyncBlocked
from .models import NamedRoutines, RoutineDetail, RoutineInput, RoutineList, RoutineUpdated, SyncApplied, SyncPreview
from .sync import _fingerprint, _index, _safe_put, apply, find_named, preview
from .providers.hevy import history
from .providers.hevy.history_models import ExerciseHistory, WorkoutDetail, WorkoutPage, WorkoutPeriod
from .providers.hevy.workout_create import CompletedExercise, CompletedWorkout, create_workout

mcp = MCPServer("Hevy MCP")
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


@lru_cache(maxsize=4)
def _mock_client(fixture: str):
    return MockHevyClient(Path(fixture))


def _client():
    if os.environ.get("HEVY_MOCK") == "1":
        fixture = os.environ.get("HEVY_MOCK_FILE")
        if not fixture:
            raise HevyError("HEVY_MOCK_FILE is required when HEVY_MOCK=1.")
        return _mock_client(fixture)
    return HevyClient()


@mcp.tool(annotations=READ)
def hevy_list_routines() -> RoutineList:
    """READ ONLY: list all Hevy routines, including IDs and titles; handles pagination."""
    rows = _client().list_routines()
    return RoutineList.model_validate({"routines": [{"id": row.get("id"), "title": row.get("title"), "updated_at": row.get("updated_at")} for row in rows]})


@mcp.tool(annotations=READ)
def hevy_get_routine(routine_id: str) -> RoutineDetail:
    """READ ONLY: retrieve one routine by Hevy ID, including exercises, sets, targets, and available settings."""
    row = _client().get_routine(routine_id)
    _index(row)  # Validate IDs and duplicates; leave documented fields intact.
    return RoutineDetail.model_validate({"routine": row, "revision_token": _fingerprint(row)})


@mcp.tool(annotations=READ)
def hevy_get_named_routines(
    routine_a_name: str,
    routine_b_name: str,
    full_workout_name: str,
) -> NamedRoutines:
    """READ ONLY: retrieve three explicitly selected routines. First call hevy_list_routines and supply their current exact titles, including emoji and internal spaces; titles can be anything. The parameter names identify output roles, not required routine titles. Matching ignores case and surrounding whitespace only. Missing or ambiguous titles fail; no fuzzy matching or writes."""
    names = (routine_a_name, routine_b_name, full_workout_name)
    if any(not name.strip() for name in names):
        raise ToolError("Routine titles must not be empty. Use current exact titles from hevy_list_routines.")
    try:
        a, b, full = find_named(_client(), names)
    except SyncBlocked:
        raise ToolError("A selected routine title was not found or is ambiguous. Call hevy_list_routines and supply current exact titles, including emoji and internal spaces; use hevy_get_routine with an ID to distinguish duplicates.") from None
    except HevyError as error:
        raise ToolError(str(error)) from None
    return NamedRoutines.model_validate({"routine_a": a, "routine_b": b, "full_workout": full})


@mcp.tool(annotations=READ)
def hevy_preview_full_sync(
    routine_a_name: str = "Routine A",
    routine_b_name: str = "Routine B",
    full_workout_name: str = "Full Workout",
) -> SyncPreview:
    """READ ONLY: show exact weight, reps, and rep range changes; never writes to Hevy."""
    return SyncPreview.model_validate(preview(_client(), (routine_a_name, routine_b_name, full_workout_name)))


@mcp.tool(annotations=WRITE)
def hevy_apply_full_sync(
    preview_token: str,
    routine_a_name: str = "Routine A",
    routine_b_name: str = "Routine B",
    full_workout_name: str = "Full Workout",
) -> SyncApplied:
    """WRITES TO HEVY: apply a fresh preview to Full Workout only. Requires its preview_token; A and B are never updated."""
    return SyncApplied.model_validate(apply(_client(), (routine_a_name, routine_b_name, full_workout_name), preview_token))


@mcp.tool(annotations=WRITE)
def hevy_update_routine(
    routine_id: str,
    expected_revision_token: str,
    routine: RoutineInput,
    allow_set_count_changes: bool = False,
    allow_exercise_additions: bool = False,
) -> RoutineUpdated:
    """WRITES TO HEVY: replace a routine after a fresh revision check. Structural changes require explicit flags; exercises cannot be deleted."""
    client = _client()
    current = client.get_routine(routine_id)
    if _fingerprint(current) != expected_revision_token:
        raise SyncBlocked("Routine changed since it was read. Retrieve it again before updating.")
    submitted = routine.model_dump()
    if submitted.get("id") != routine_id:
        raise SyncBlocked("Routine ID does not match the requested update ID.")
    old_index, new_index = _index(current), _index(submitted)
    old_ids, new_ids = set(old_index), set(new_index)
    if old_ids - new_ids:
        raise SyncBlocked("Exercises cannot be deleted by this tool.")
    if new_ids - old_ids and not allow_exercise_additions:
        raise SyncBlocked("Adding exercises requires allow_exercise_additions=true.")
    for template_id in old_ids:
        if len(old_index[template_id]["sets"]) != len(new_index[template_id]["sets"]) and not allow_set_count_changes:
            raise SyncBlocked("Changing set counts requires allow_set_count_changes=true.")
    payload = _safe_put(submitted)
    updated = client.update_routine(routine_id, payload)
    return RoutineUpdated.model_validate({"updated": True, "routine": updated})


@mcp.tool(annotations=READ)
def hevy_list_workouts(page: int = 1, page_size: int = 5) -> WorkoutPage:
    """READ ONLY: fetch one workout page (1-10 workouts), including exercises and sets. Use next_page to continue."""
    return history.list_workouts(_client(), page, page_size)


@mcp.tool(annotations=READ)
def hevy_get_workouts_by_date(start_date: str, end_date: str, start_page: int = 1,
                              page_size: int = 10, max_pages: int = 5) -> WorkoutPeriod:
    """READ ONLY: filter workout start times in [start_date,end_date), with timezone-aware ISO timestamps. Scan at most max_pages (1-20). A false scan_complete means results are partial; continue with next_page and the same page_size. No ordering is assumed."""
    return history.workouts_by_date(_client(), start_date, end_date, start_page, page_size, max_pages)


@mcp.tool(annotations=READ)
def hevy_get_workout(workout_id: str) -> WorkoutDetail:
    """READ ONLY: fetch one complete historical workout by ID, preserving exercises, sets and available metrics."""
    return WorkoutDetail.model_validate({"workout": _client().get_workout(workout_id)})


@mcp.tool(annotations=READ)
def hevy_get_exercise_history(exercise_template_id: str, start_date: str, end_date: str) -> ExerciseHistory:
    """READ ONLY: fetch set-level history for one exercise and required ISO timestamp period [start_date,end_date). Hevy does not document pagination here; use a narrow period. No results are silently truncated."""
    return history.exercise_history(_client(), exercise_template_id, start_date, end_date)


class WorkoutToolError(HevyError, ToolError):
    """Expected, sanitized errors surfaced to the MCP client."""


@mcp.tool(annotations=WRITE)
def hevy_create_workout(title: str, start_time: str, end_time: str,
                        exercises: Annotated[list[CompletedExercise], Field(min_length=1)]) -> WorkoutDetail:
    """WRITE: create one completed workout in Hevy, preserving exercise/set order. Requires title, timezone-aware ISO 8601 start/end timestamps, template IDs, kg and integer reps. Set types: warmup/normal/failure/dropset (default normal). Does not update routines or other workouts. Explicit invocation writes immediately; check Hevy before retrying an uncertain result to avoid duplicates."""
    try:
        workout = CompletedWorkout.model_validate({"title": title, "start_time": start_time,
                                                  "end_time": end_time, "exercises": exercises})
    except ValidationError as error:
        # Never echo input values or full exception repr in a tool error.
        safe_fields = {"title", "start_time", "end_time", "exercises", "exercise_template_id", "sets", "weight_kg", "reps", "type"}
        fields = sorted({".".join(str(part) if isinstance(part, int) or part in safe_fields else "unknown_field" for part in item["loc"]) or "workout" for item in error.errors()})
        raise WorkoutToolError("Invalid workout: check " + ", ".join(fields) + ". Title/exercises/sets must not be empty; reps must be non-negative integers, kg finite and non-negative, and times valid ISO 8601 with end >= start.") from None
    try:
        return create_workout(_client(), workout)
    except HevyError as error:
        raise WorkoutToolError(str(error)) from None






# Additive tools: expected errors use the MCP SDK's deliberate-error channel.
from .providers.hevy import extensions
from .providers.hevy.extensions import (ExerciseTemplate, TemplateSearch, NewRoutine,
    RoutineCreated, SetCorrection, WorkoutEdit, Statistics)


def _extension_call(handler, *args, **kwargs):
    try:
        return handler(_client(), *args, **kwargs)
    except ValidationError:
        raise WorkoutToolError("Invalid input or Hevy schema. Check template IDs, non-empty title/exercises/sets, strict non-negative metrics and ordered rep ranges. Input values withheld.") from None
    except HevyError as error:
        raise WorkoutToolError(str(error)) from None


@mcp.tool(annotations=READ)
def hevy_search_exercises(query: str, start_page: int = 1, max_pages: int = 10) -> TemplateSearch:
    """READ ONLY: search official Hevy exercise titles case-insensitively by all words in query. Scan 100 templates/page, at most max_pages (1-20). scan_complete=false means results are partial; continue with next_page and combine results. Returns IDs and available metadata."""
    return _extension_call(extensions.search, query, start_page, max_pages)


@mcp.tool(annotations=READ)
def hevy_get_exercise_template(exercise_template_id: str) -> ExerciseTemplate:
    """READ ONLY: retrieve the official exercise template ID, title, exercise type, muscles, equipment and custom status. Use its type when constructing sets."""
    return _extension_call(extensions.template, exercise_template_id)


@mcp.tool(annotations=WRITE)
def hevy_create_routine(routine: NewRoutine) -> RoutineCreated:
    """WRITE: create one new routine, preserving exercise/set order. Supports notes, folder_id (null=My Routines), rest_seconds, superset_id and targets including rep_range. Validates template existence. Returns the saved routine and new ID. No automatic POST retry; check Hevy after an uncertain result."""
    return _extension_call(extensions.create_routine, routine)


@mcp.tool(annotations=WRITE)
def hevy_update_workout(workout_id: str, corrections: Annotated[list[SetCorrection], Field(min_length=1)],
                        is_private: extensions.StrictBool, expected_revision_token: str | None = None) -> WorkoutEdit:
    """WRITE with required preview: omit expected_revision_token to fetch current workout and return a diff/token WITHOUT writing; repeat identical corrections with that token to apply. Indices are zero-based array positions. Correct weight_kg, reps or type; never add/delete/reorder exercises or sets. Explicit is_private is required because Hevy defaults omitted privacy to false. Checks revision and re-reads just before PUT; API has no atomic conditional write, so avoid concurrent edits in Hevy."""
    return _extension_call(extensions.update_workout, workout_id, corrections, is_private, expected_revision_token)


@mcp.tool(annotations=READ)
def hevy_get_personal_records(start_date: str, end_date: str, start_page: int = 1, max_pages: int = 20) -> Statistics:
    """READ ONLY: observed exercise records within [start_date,end_date), calculated from official workouts: maximum kg, maximum reps, best set kg*reps and total volume. Includes all set types; not estimated 1RM or bodyweight-adjusted load. scan_complete=false means partial results, NOT full-period/all-time records; continue next_page and aggregate."""
    return _extension_call(extensions.statistics, start_date, end_date, None, start_page, max_pages)


@mcp.tool(annotations=READ)
def hevy_get_exercise_stats(exercise_template_id: str, start_date: str, end_date: str,
                            start_page: int = 1, max_pages: int = 20) -> Statistics:
    """READ ONLY: calculate one exercise's observed records, latest sets, per-workout progression, distinct workout count and kg*reps volume over [start_date,end_date). Includes all set types. Null kg/reps contribute no volume. Scan at most max_pages (1-20); partial scans require next_page continuation and aggregation."""
    return _extension_call(extensions.statistics, start_date, end_date, exercise_template_id, start_page, max_pages)


@mcp.tool(annotations=WRITE)
def hevy_clone_routine(routine_id: str, title: str, folder_id: extensions.NonnegativeInt | None = None) -> RoutineCreated:
    """WRITE: clone an existing routine into a new routine with a new title/folder (null=My Routines), preserving exercises/sets/order/notes/rest. Original unchanged. Unknown or unsupported populated metrics block a lossy clone. Check Hevy before retrying an uncertain create."""
    return _extension_call(extensions.clone_routine, routine_id, title, folder_id)


@mcp.tool(annotations=WRITE)
def hevy_create_routine_from_workout(workout_id: str, title: str, rest_seconds: extensions.NonnegativeInt = 90,
                                     folder_id: extensions.NonnegativeInt | None = None) -> RoutineCreated:
    """WRITE: create a new routine from an existing completed workout, preserving order and supported set targets/notes/supersets. Explicit rest_seconds (default 90) because workouts have no routine rest timer. RPE is omitted: routine create API does not support it. Workout unchanged; no POST retry after uncertain results."""
    return _extension_call(extensions.routine_from_workout, workout_id, title, rest_seconds, folder_id)


def register(target):
    """Register exactly the upstream handlers, preserving their contracts."""
    for tool in mcp._tool_manager.list_tools():
        target.tool(annotations=tool.annotations)(tool.fn)


if __name__ == '__main__':
    # Local synthetic stdio regression interface; HAOS uses run.py exclusively.
    mcp.run(transport='stdio')
