"""Additive Hevy tools; documented routes only, bounded reads and checked writes."""
from copy import deepcopy
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from ...errors import HevyError, SchemaError, SyncBlocked
from ...models import ReadRoutine
from ...sync import _fingerprint
from .history import workouts_by_date
from .history_models import Workout, WorkoutDetail
from .workout_create import normalize_created

NonnegativeInt = Annotated[StrictInt, Field(ge=0)]
NonnegativeNumber = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
TemplateID = Annotated[StrictStr, Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")]
SetType = Literal["warmup", "normal", "failure", "dropset"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Range(Input):
    start: NonnegativeInt
    end: NonnegativeInt

    @model_validator(mode="after")
    def ordered(self):
        if self.start > self.end:
            raise ValueError("rep_range start must be <= end")
        return self


class RoutineSet(Input):
    type: SetType = "normal"
    weight_kg: NonnegativeNumber | None = None
    reps: NonnegativeInt | None = None
    rep_range: Range | None = None
    distance_meters: NonnegativeInt | None = None
    duration_seconds: NonnegativeInt | None = None
    custom_metric: NonnegativeNumber | None = None

    @model_validator(mode="after")
    def target(self):
        if all(getattr(self, key) is None for key in ("reps", "rep_range", "distance_meters", "duration_seconds", "custom_metric")):
            raise ValueError("set requires a rep, range, distance, duration or custom target")
        if self.reps is not None and self.rep_range is not None:
            raise ValueError("use either reps or rep_range, not both")
        return self


class RoutineExercise(Input):
    exercise_template_id: TemplateID
    rest_seconds: NonnegativeInt | None = None
    superset_id: NonnegativeInt | None = None
    notes: StrictStr | None = None
    sets: Annotated[list[RoutineSet], Field(min_length=1)]


class NewRoutine(Input):
    title: Annotated[StrictStr, Field(min_length=1)]
    exercises: Annotated[list[RoutineExercise], Field(min_length=1)]
    notes: StrictStr | None = None
    folder_id: NonnegativeInt | None = None

    @model_validator(mode="after")
    def title_nonblank(self):
        if not self.title.strip():
            raise ValueError("title must not be blank")
        return self


class ExerciseTemplate(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    exercise_template_id: str
    title: str
    type: str | None = None
    primary_muscle_group: str | None = None
    secondary_muscle_groups: list[str] | None = None
    equipment: str | None = None
    is_custom: bool | None = None


class TemplateSearch(Input):
    query: str
    exercises: list[ExerciseTemplate]
    pages_scanned: int
    next_page: int | None
    scan_complete: bool


class RoutineCreated(Input):
    routine: ReadRoutine


def template(client, identifier):
    # Validate syntax before HTTP; Hevy is the authority for existence.
    from pydantic import TypeAdapter
    TypeAdapter(TemplateID).validate_python(identifier)
    row = client.get_exercise_template(identifier)
    if not isinstance(row, dict) or row.get("id") != identifier:
        raise SchemaError("Hevy returned an invalid or mismatched exercise template.")
    try:
        return ExerciseTemplate.model_validate({**row, "exercise_template_id": identifier})
    except ValueError:
        raise SchemaError("Hevy returned an unexpected exercise template schema.") from None


def search(client, query, start_page=1, max_pages=10):
    if not isinstance(query, str) or not query.strip():
        raise HevyError("query must contain at least one search term.")
    if type(start_page) is not int or start_page < 1 or type(max_pages) is not int or not 1 <= max_pages <= 20:
        raise HevyError("start_page must be >= 1; max_pages must be 1-20.")
    terms = query.casefold().split()
    found, seen, count = [], set(), None
    next_page, scanned = start_page, 0
    for _ in range(max_pages):
        data = client.list_exercise_templates(next_page, 100)
        rows, page_count = data.get("exercise_templates"), data.get("page_count")
        if (type(data.get("page")) is not int or data["page"] != next_page or type(page_count) is not int
                or page_count < 0 or not isinstance(rows, list) or len(rows) > 100
                or (page_count < next_page and not (next_page == 1 and page_count == 0 and not rows))
                or (not rows and page_count > 0) or (page_count == 0 and rows)
                or (count is not None and count != page_count)):
            raise SchemaError("Hevy template pagination changed or is invalid; retry the search.")
        count = page_count
        for row in rows:
            try:
                item = ExerciseTemplate.model_validate({**row, "exercise_template_id": row["id"]})
            except (ValueError, TypeError, KeyError):
                raise SchemaError("Hevy returned an unexpected exercise template schema.") from None
            if item.id in seen:
                raise SchemaError("Hevy repeated a template during pagination; retry the search.")
            seen.add(item.id)
            if all(term in item.title.casefold() for term in terms):
                found.append(item)
        scanned += 1
        next_page = next_page + 1 if next_page < page_count else None
        if next_page is None:
            break
    return TemplateSearch(query=query, exercises=found, pages_scanned=scanned,
                          next_page=next_page, scan_complete=next_page is None)


def create_routine(client, routine):
    routine = NewRoutine.model_validate(routine)
    for identifier in dict.fromkeys(e.exercise_template_id for e in routine.exercises):
        template(client, identifier)
    payload = routine.model_dump(exclude_none=True)
    # API explicitly uses null for the default folder.
    payload["folder_id"] = routine.folder_id
    try:
        response = client.create_routine({"routine": payload})
    except HevyError as error:
        raise HevyError(f"{error} Creation is not confirmed; check Hevy before retrying.") from None
    try:
        row = normalize_created(response, "routine")
        identifier = row.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError()
        # Re-read the actual saved routine; POST is never repeated.
        saved = client.get_routine(identifier)
        if saved.get("id") != identifier:
            raise ValueError()
        return RoutineCreated(routine=ReadRoutine.model_validate(saved))
    except (ValueError, HevyError):
        raise SchemaError("Routine creation may have succeeded, but confirmation failed. Check Hevy before retrying.") from None


class SetCorrection(Input):
    exercise_index: NonnegativeInt
    set_index: NonnegativeInt
    weight_kg: NonnegativeNumber | None = None
    reps: NonnegativeInt | None = None
    type: SetType | None = None

    @model_validator(mode="after")
    def changes(self):
        if not (self.model_fields_set & {"weight_kg", "reps", "type"}):
            raise ValueError("correction requires at least one field")
        if "type" in self.model_fields_set and self.type is None:
            raise ValueError("set type cannot be null")
        return self


class ChangeValues(Input):
    weight_kg: NonnegativeNumber | None = None
    reps: NonnegativeInt | None = None
    type: SetType | None = None


class SetChange(Input):
    exercise_index: NonnegativeInt
    set_index: NonnegativeInt
    exercise_template_id: str
    changed_fields: list[Literal["weight_kg", "reps", "type"]]
    old: ChangeValues
    new: ChangeValues


class WorkoutEdit(Input):
    workout_id: str
    applied: bool
    revision_token: str
    changes: list[SetChange]
    workout: Workout


def update_workout(client, workout_id, corrections, is_private, expected_revision_token=None):
    if type(is_private) is not bool:
        raise HevyError("is_private must be explicitly true or false; Hevy defaults omitted privacy to false.")
    if not workout_id.strip() or not corrections:
        raise HevyError("workout_id and at least one correction are required.")
    corrections = [SetCorrection.model_validate(c) for c in corrections]
    current = client.get_workout(workout_id)
    if current.get("id") != workout_id:
        raise SchemaError("Hevy returned a different workout.")
    parsed = Workout.model_validate(current)
    changed = deepcopy(current)
    changed["is_private"] = is_private
    seen, diff = set(), []
    for correction in corrections:
        position = (correction.exercise_index, correction.set_index)
        if position in seen:
            raise SyncBlocked("Duplicate set corrections are not allowed.")
        seen.add(position)
        try:
            row = changed["exercises"][position[0]]["sets"][position[1]]
        except (IndexError, KeyError, TypeError):
            raise SyncBlocked("Correction index is outside the current workout.") from None
        values = correction.model_dump(exclude_unset=True, exclude={"exercise_index", "set_index"})
        diff.append({"exercise_index": position[0], "set_index": position[1],
                     "exercise_template_id": changed["exercises"][position[0]]["exercise_template_id"],
                     "changed_fields": sorted(values), "old": {key: row.get(key) for key in values}, "new": values})
        row.update(values)
    # Token includes the exact proposed change so a preview cannot authorize another edit.
    token = _fingerprint(current, {"corrections": [c.model_dump(exclude_unset=True) for c in corrections], "is_private": is_private})
    if expected_revision_token is None:
        return WorkoutEdit(workout_id=workout_id, applied=False, revision_token=token, changes=diff, workout=parsed)
    if expected_revision_token != token:
        raise SyncBlocked("Workout or proposed corrections changed; request a new preview.")
    payload = _workout_put(changed)
    # A second GET narrows the unavoidable race; API has no conditional PUT/ETag.
    if client.get_workout(workout_id) != current:
        raise SyncBlocked("Workout changed before writing; request a new preview.")
    try:
        client.update_workout(workout_id, {"workout": payload})
        saved = client.get_workout(workout_id)
        if saved.get("id") != workout_id:
            raise SchemaError("Workout confirmation returned a different ID.")
        result = Workout.model_validate(saved)
    except (HevyError, ValueError):
        raise HevyError("Workout update is not confirmed; check Hevy before retrying.") from None
    return WorkoutEdit(workout_id=workout_id, applied=True, revision_token=token, changes=diff, workout=result)


def _workout_put(row):
    # Reject unknown writable data rather than silently dropping new API fields.
    top = {"id", "title", "routine_id", "description", "start_time", "end_time", "created_at", "updated_at", "is_private", "exercises"}
    exercise = {"index", "title", "exercise_template_id", "notes", "superset_id", "sets"}
    sets = {"index", "type", "weight_kg", "reps", "distance_meters", "duration_seconds", "custom_metric", "rpe"}
    if set(row) - top or any(set(e) - exercise or any(set(s) - sets for s in e["sets"]) for e in row["exercises"]):
        raise SchemaError("Workout schema has unknown fields; refusing a potentially lossy replacement.")
    if not row.get("end_time"):
        raise SyncBlocked("Workout has no end_time; cannot safely replace it.")
    # Preserve all documented editable fields, including nullable metrics.
    result = {key: row[key] for key in ("title", "description", "start_time", "end_time", "is_private") if key in row}
    result["exercises"] = [{**{key: e[key] for key in ("exercise_template_id", "notes", "superset_id") if key in e},
                            "sets": [{k: v for k, v in s.items() if k != "index"} for s in e["sets"]]} for e in row["exercises"]]
    return result


def clone_routine(client, routine_id, title, folder_id=None):
    original = client.get_routine(routine_id)
    if set(original) - {"id", "title", "folder_id", "notes", "updated_at", "created_at", "exercises"}:
        raise SchemaError("Unknown routine settings; refusing lossy clone.")
    exercises = []
    for exercise in original["exercises"]:
        allowed = {"index", "title", "exercise_template_id", "rest_seconds", "superset_id", "notes", "sets"}
        if set(exercise) - allowed:
            raise SchemaError("Unknown exercise fields; refusing lossy clone.")
        item = {key: value for key, value in exercise.items() if key not in {"index", "title", "sets"}}
        # Hevy read schema declares rest_seconds as string; only exact integers are accepted.
        if isinstance(item.get("rest_seconds"), str):
            if not item["rest_seconds"].isdigit():
                raise SchemaError("Routine rest time is not an exact non-negative integer.")
            item["rest_seconds"] = int(item["rest_seconds"])
        item["sets"] = []
        for row in exercise["sets"]:
            if row.get("rpe") is not None:
                raise SyncBlocked("Routine create API cannot preserve RPE; clone refused.")
            item["sets"].append({key: value for key, value in row.items() if key not in {"index", "rpe"}})
        exercises.append(item)
    return create_routine(client, {"title": title, "notes": original.get("notes"),
                                   "folder_id": folder_id, "exercises": exercises})


def routine_from_workout(client, workout_id, title, rest_seconds=90, folder_id=None):
    workout = client.get_workout(workout_id)
    exercises = []
    fields = {"type", "weight_kg", "reps", "distance_meters", "duration_seconds", "custom_metric"}
    for e in workout["exercises"]:
        if any(set(s) - (fields | {"index", "rpe"}) for s in e["sets"]):
            raise SchemaError("Unknown workout set metrics; conversion refused.")
        exercises.append({"exercise_template_id": e["exercise_template_id"], "notes": e.get("notes"),
                          "superset_id": e.get("superset_id"), "rest_seconds": rest_seconds,
                          "sets": [{k: v for k, v in s.items() if k in fields} for s in e["sets"]]})
    return create_routine(client, {"title": title, "notes": workout.get("description"), "folder_id": folder_id, "exercises": exercises})


class ObservedSet(Input):
    type: str
    weight_kg: NonnegativeNumber | None
    reps: NonnegativeInt | None


class Progression(Input):
    workout_id: str
    start_time: str
    sets: list[ObservedSet]


class ExerciseStats(Input):
    exercise_template_id: str
    workout_count: int
    set_count: int
    highest_weight_kg: float | None
    highest_reps: int | None
    best_set_volume_kg_reps: float | None
    total_volume_kg_reps: float
    latest_workout_start_time: str | None
    latest_sets: list[ObservedSet]
    progression: list[Progression]


class Statistics(Input):
    start_date: str
    end_date: str
    exercises: list[ExerciseStats]
    pages_scanned: int
    next_page: int | None
    scan_complete: bool
    definition: str


def statistics(client, start_date, end_date, exercise_template_id=None, start_page=1, max_pages=20):
    if exercise_template_id is not None:
        template(client, exercise_template_id)
    period = workouts_by_date(client, start_date, end_date, start_page, 10, max_pages)
    grouped = {}
    for workout in sorted(period.workouts, key=lambda w: (datetime.fromisoformat(w.start_time.replace("Z", "+00:00")), w.id)):
        for exercise in workout.exercises:
            if exercise_template_id is not None and exercise.exercise_template_id != exercise_template_id:
                continue
            target = grouped.setdefault(exercise.exercise_template_id, {})
            entry = target.setdefault(workout.id, {"workout_id": workout.id, "start_time": workout.start_time, "sets": []})
            entry["sets"].extend(s.model_dump(include={"type", "weight_kg", "reps"}) for s in exercise.sets)
    if exercise_template_id is not None:
        grouped.setdefault(exercise_template_id, {})
    result = []
    for identifier, sessions in grouped.items():
        rows = list(sessions.values())
        sets = [s for row in rows for s in row["sets"]]
        weights = [s["weight_kg"] for s in sets if s["weight_kg"] is not None]
        reps = [s["reps"] for s in sets if s["reps"] is not None]
        volumes = [s["weight_kg"] * s["reps"] for s in sets if s["weight_kg"] is not None and s["reps"] is not None]
        result.append(ExerciseStats(exercise_template_id=identifier, workout_count=len(rows), set_count=len(sets),
                     highest_weight_kg=max(weights, default=None), highest_reps=max(reps, default=None),
                     best_set_volume_kg_reps=max(volumes, default=None), total_volume_kg_reps=sum(volumes),
                     latest_workout_start_time=rows[-1]["start_time"] if rows else None, latest_sets=rows[-1]["sets"] if rows else [], progression=rows))
    return Statistics(start_date=start_date, end_date=end_date, exercises=result, pages_scanned=period.pages_scanned,
                      next_page=period.next_page, scan_complete=period.scan_complete,
                      definition="Observed records in [start_date,end_date), including all set types; volume=weight_kg*reps, excluding null metrics. No bodyweight/1RM estimate. Partial scans are not full-period records; paginate and aggregate.")
