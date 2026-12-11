"""Bounded read-only history queries. Never assumes upstream date ordering."""
from datetime import datetime, timezone

from ...errors import HevyError, SchemaError
from .history_models import ExerciseHistory, WorkoutPage, WorkoutPeriod


def timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise HevyError("Dates must be ISO 8601 timestamps with an explicit timezone.") from None


def period(start_date: str, end_date: str):
    start, end = timestamp(start_date), timestamp(end_date)
    if start >= end:
        raise HevyError("start_date must be earlier than end_date.")
    return start, end


def list_workouts(client, page=1, page_size=5) -> WorkoutPage:
    data = client.list_workouts(page, page_size)
    return WorkoutPage.model_validate({**data, "next_page": page + 1 if page < data["page_count"] else None})


def workouts_by_date(client, start_date, end_date, start_page=1, page_size=10, max_pages=5) -> WorkoutPeriod:
    start, end = period(start_date, end_date)
    if type(max_pages) is not int or not 1 <= max_pages <= 20:
        raise HevyError("max_pages must be between 1 and 20.")
    rows, seen, scanned = [], set(), 0
    initial_page_count = None
    next_page = start_page
    for _ in range(max_pages):
        page = list_workouts(client, next_page, page_size)
        if initial_page_count is not None and page.page_count != initial_page_count:
            raise SchemaError("Hevy page count changed during the scan; retry the query.")
        initial_page_count = page.page_count
        scanned += 1
        for workout in page.workouts:
            if workout.id in seen:
                raise SchemaError("Hevy repeated a workout while paging; retry the query.")
            seen.add(workout.id)
            if start <= timestamp(workout.start_time) < end:
                rows.append(workout)
        next_page = page.next_page
        if next_page is None:
            break
    return WorkoutPeriod(start_date=start_date, end_date=end_date, workouts=rows,
                         pages_scanned=scanned, next_page=next_page,
                         scan_complete=next_page is None)


def exercise_history(client, exercise_template_id, start_date, end_date) -> ExerciseHistory:
    start, end = period(start_date, end_date)
    data = client.get_exercise_history(exercise_template_id, start.isoformat(), end.isoformat())
    result = ExerciseHistory.model_validate({**data, "exercise_template_id": exercise_template_id,
                                            "start_date": start_date, "end_date": end_date})
    if any(row.exercise_template_id != exercise_template_id for row in result.exercise_history):
        raise SchemaError("Hevy returned history for a different exercise.")
    # Apply the same half-open interval even if upstream includes the end boundary.
    result.exercise_history = [row for row in result.exercise_history
                               if start <= timestamp(row.workout_start_time) < end]
    return result
