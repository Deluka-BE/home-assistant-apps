"""Read models retain additional upstream fields and nullable measurements."""
from pydantic import BaseModel, ConfigDict


class HistoryRecord(BaseModel):
    model_config = ConfigDict(extra="allow")


class WorkoutSet(HistoryRecord):
    index: int | None = None
    type: str
    weight_kg: float | None = None
    reps: int | None = None
    distance_meters: float | None = None
    duration_seconds: float | None = None
    rpe: float | None = None
    custom_metric: float | None = None


class WorkoutExercise(HistoryRecord):
    index: int | None = None
    title: str | None = None
    exercise_template_id: str
    sets: list[WorkoutSet]


class Workout(HistoryRecord):
    id: str
    title: str
    routine_id: str | None = None
    start_time: str
    end_time: str | None = None
    updated_at: str | None = None
    created_at: str | None = None
    exercises: list[WorkoutExercise]


class WorkoutPage(HistoryRecord):
    page: int
    page_count: int
    workouts: list[Workout]
    next_page: int | None


class WorkoutPeriod(HistoryRecord):
    start_date: str
    end_date: str
    workouts: list[Workout]
    pages_scanned: int
    next_page: int | None
    scan_complete: bool


class WorkoutDetail(HistoryRecord):
    workout: Workout


class ExerciseHistoryEntry(HistoryRecord):
    workout_id: str
    workout_title: str
    workout_start_time: str
    workout_end_time: str | None = None
    exercise_template_id: str
    weight_kg: float | None = None
    reps: int | None = None
    distance_meters: float | None = None
    duration_seconds: float | None = None
    rpe: float | None = None
    custom_metric: float | None = None
    set_type: str | None = None


class ExerciseHistory(HistoryRecord):
    exercise_template_id: str
    start_date: str
    end_date: str
    exercise_history: list[ExerciseHistoryEntry]
    pagination_supported: bool = False
