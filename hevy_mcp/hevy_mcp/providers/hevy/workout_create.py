"""Minimal completed weight/reps workout input for official POST /v1/workouts."""
from datetime import datetime, timezone
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from ...errors import HevyError, SchemaError
from .history_models import WorkoutDetail


class CompletedSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weight_kg: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
    reps: Annotated[StrictInt, Field(ge=0)]
    type: Literal["warmup", "normal", "failure", "dropset"] = "normal"


class CompletedExercise(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise_template_id: Annotated[StrictStr, Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")]
    sets: Annotated[list[CompletedSet], Field(min_length=1)]


class CompletedWorkout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr
    start_time: StrictStr
    end_time: StrictStr
    exercises: Annotated[list[CompletedExercise], Field(min_length=1)]

    @field_validator("title")
    @classmethod
    def title_not_empty(cls, value):
        if not value.strip():
            raise ValueError("title must not be empty")
        return value.strip()

    @field_validator("start_time", "end_time")
    @classmethod
    def timestamp(cls, value):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value):
            raise ValueError("timestamp must be ISO 8601 with time and timezone, e.g. 2026-09-26T12:00:00Z")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("timestamp is not a valid calendar date/time") from None
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    @model_validator(mode="after")
    def time_order(self):
        if datetime.fromisoformat(self.end_time.replace("Z", "+00:00")) < datetime.fromisoformat(self.start_time.replace("Z", "+00:00")):
            raise ValueError("end_time must not be before start_time")
        return self


def create_workout(client, workout: CompletedWorkout) -> WorkoutDetail:
    # Arrays are passed unchanged: never sort or deduplicate exercises or sets.
    # No automatic retry: a lost POST response can mean the workout was created.
    try:
        row = client.create_workout({"workout": workout.model_dump()})
    except HevyError as error:
        raise HevyError(f"{error} Workout creation is not confirmed; check Hevy before retrying to avoid duplicates.") from None
    try:
        row = normalize_created(row, "workout")
        try:
            return WorkoutDetail.model_validate({"workout": row})
        except ValueError:
            # A successful POST with only a resource ID can be confirmed by GET.
            # Never issue another POST or infer an ID from matching titles.
            identifier = row.get("id")
            if not isinstance(identifier, str) or not identifier:
                raise ValueError()
            saved = client.get_workout(identifier)
            if saved.get("id") != identifier:
                raise ValueError()
            return WorkoutDetail.model_validate({"workout": saved})
    except (ValueError, HevyError):
        raise SchemaError("Hevy returned an unexpected created-workout schema. The workout may already exist; check Hevy before retrying.") from None


def normalize_created(value, key):
    """Accept a direct resource or a single-resource envelope, never guess a match."""
    if isinstance(value, dict) and key in value:
        value = value[key]
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError("ambiguous resource response")
        value = value[0]
    if not isinstance(value, dict):
        raise ValueError("invalid resource response")
    return value
