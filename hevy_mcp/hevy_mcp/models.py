"""Explicit tool input shape for a checked full-routine replacement."""

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RepRange(StrictModel):
    start: int
    end: int


class SetInput(StrictModel):
    index: int
    type: str
    weight_kg: float | None
    reps: int | None
    rep_range: RepRange | None
    distance_meters: float | None
    duration_seconds: int | None
    rpe: float | None
    custom_metric: float | None


class ExerciseInput(StrictModel):
    index: int
    title: str
    exercise_template_id: str
    superset_id: int | None
    rest_seconds: int | None
    notes: str | None
    sets: list[SetInput]


class RoutineInput(StrictModel):
    id: str
    title: str
    folder_id: int | None
    notes: str | None
    updated_at: str | None = None
    created_at: str | None = None
    exercises: list[ExerciseInput]


class TargetSet(StrictModel):
    weight_kg: float | None
    reps: int | None
    rep_range: RepRange | None


class SyncChange(StrictModel):
    exercise_template_id: str
    exercise: str | None
    source: str
    old: list[TargetSet]
    new: list[TargetSet]


class SyncConflict(StrictModel):
    exercise_template_id: str
    exercise: str | None
    routine_a: list[TargetSet] | None = None
    routine_b: list[TargetSet] | None = None
    reason: str | None = None


class PreservedExercise(StrictModel):
    exercise_template_id: str
    reason: str


class SyncPreview(StrictModel):
    destination_id: str
    preview_token: str
    changes: list[SyncChange]
    conflicts: list[SyncConflict]
    blockers: list[str]
    source_only_exercise_ids: list[str]
    preserved_full_only: list[PreservedExercise]
    can_apply: bool


class RoutineSummary(StrictModel):
    id: str
    title: str
    updated_at: str | None = None


class RoutineList(StrictModel):
    routines: list[RoutineSummary]


class ReadSet(BaseModel):
    model_config = ConfigDict(extra="allow")
    index: int | None = None
    type: str
    weight_kg: float | None = None
    reps: int | None = None
    rep_range: RepRange | None = None


class ReadExercise(BaseModel):
    model_config = ConfigDict(extra="allow")
    index: int | None = None
    title: str | None = None
    exercise_template_id: str
    rest_seconds: int | str | None = None
    sets: list[ReadSet]


class ReadRoutine(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    title: str
    folder_id: int | None = None
    notes: str | None = None
    updated_at: str | None = None
    exercises: list[ReadExercise]


class RoutineDetail(StrictModel):
    routine: ReadRoutine
    revision_token: str


class NamedRoutines(StrictModel):
    routine_a: ReadRoutine
    routine_b: ReadRoutine
    full_workout: ReadRoutine


class RoutineUpdated(StrictModel):
    updated: bool
    routine: ReadRoutine


class SyncApplied(StrictModel):
    applied: bool
    destination_id: str
    changes: list[SyncChange]
    updated_routine: ReadRoutine
