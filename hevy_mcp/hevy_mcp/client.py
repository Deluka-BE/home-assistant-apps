"""Small official Hevy Public API client. No credential or body logging."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .errors import HevyError, SchemaError

BASE_URL = "https://api.hevyapp.com"


def _object(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise SchemaError(f"Hevy returned an unexpected {label} shape.")
    return value


class HevyClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("HEVY_API_KEY", "")
        if not self.api_key:
            raise HevyError("HEVY_API_KEY is not set. Configure it in the server environment.")

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(
            BASE_URL + path,
            data=data,
            method=method,
            headers={"api-key": self.api_key, "Accept": "application/json", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                return _object(json.load(response), "response")
        except HTTPError as exc:
            status = exc.code
            exc.close()  # Avoid cleanup warnings echoing untrusted upstream reason strings.
            if status == 429:
                raise HevyError("Hevy rate limit reached. Retry later.") from None
            if status in (401, 403):
                raise HevyError(f"Hevy denied access (HTTP {status}). Check API key and account access.") from None
            if status == 404:
                raise HevyError("Hevy resource was not found (HTTP 404).") from None
            raise HevyError(f"Hevy API request failed (HTTP {status}).") from None
        except (URLError, TimeoutError) as exc:
            raise HevyError("Could not reach Hevy. Check the connection and retry.") from None
        except (ValueError, TypeError):
            raise SchemaError("Hevy returned invalid JSON.") from None

    def list_workouts(self, page: int = 1, page_size: int = 5) -> dict:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 10:
            raise HevyError("page must be >= 1 and page_size must be between 1 and 10.")
        data = self._request("GET", f"/v1/workouts?{urlencode({'page': page, 'pageSize': page_size})}")
        rows, count = data.get("workouts"), data.get("page_count")
        if (type(data.get("page")) is not int or data.get("page") != page or type(count) is not int or count < 0
                or not isinstance(rows, list) or len(rows) > page_size
                or (count < page and not (page == 1 and count == 0 and not rows))
                or (not rows and count > 0)):
            raise SchemaError("Hevy workout pagination changed or is invalid.")
        return {**data, "workouts": [_object(row, "workout") for row in rows]}

    def get_workout(self, workout_id: str) -> dict:
        if not workout_id.strip():
            raise HevyError("workout_id must not be empty.")
        data = self._request("GET", f"/v1/workouts/{quote(workout_id, safe='')}")
        # Accept the documented direct object and Hevy's detail envelope.
        return _object(data.get("workout", data), "workout detail")

    def create_workout(self, payload: dict) -> dict:
        # Official API documents a direct Workout object for HTTP 201.
        return _object(self._request("POST", "/v1/workouts", payload), "created workout")

    def list_exercise_templates(self, page=1, page_size=100):
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise HevyError("page must be >= 1 and page_size between 1 and 100.")
        return self._request("GET", f"/v1/exercise_templates?{urlencode({'page': page, 'pageSize': page_size})}")

    def get_exercise_template(self, exercise_template_id):
        return self._request("GET", f"/v1/exercise_templates/{quote(exercise_template_id, safe='')}")

    def create_routine(self, payload):
        return self._request("POST", "/v1/routines", payload)

    def update_workout(self, workout_id, payload):
        return self._request("PUT", f"/v1/workouts/{quote(workout_id, safe='')}", payload)

    def get_exercise_history(self, exercise_template_id: str, start_date: str, end_date: str) -> dict:
        if not exercise_template_id.strip():
            raise HevyError("exercise_template_id must not be empty.")
        query = urlencode({"start_date": start_date, "end_date": end_date})
        data = self._request("GET", f"/v1/exercise_history/{quote(exercise_template_id, safe='')}?{query}")
        rows = data.get("exercise_history")
        if not isinstance(rows, list):
            raise SchemaError("Hevy exercise history changed or is invalid.")
        return {**data, "exercise_history": [_object(row, "exercise history entry") for row in rows]}

    def list_routines(self) -> list[dict]:
        result: list[dict] = []
        page = 1
        while True:
            data = self._request("GET", f"/v1/routines?{urlencode({'page': page, 'pageSize': 10})}")
            rows = data.get("routines")
            count = data.get("page_count")
            if not isinstance(rows, list) or not isinstance(count, int) or (count < page and not (page == 1 and count == 0 and not rows)):
                raise SchemaError("Hevy routine pagination changed or is invalid.")
            result.extend(_object(row, "routine") for row in rows)
            if page >= count:
                return result
            if page >= 1000:
                raise SchemaError("Hevy routine pagination exceeded the safety limit.")
            page += 1

    def get_routine(self, routine_id: str) -> dict:
        data = self._request("GET", f"/v1/routines/{quote(routine_id, safe='')}")
        return _object(data.get("routine"), "routine detail")

    def update_routine(self, routine_id: str, payload: dict) -> dict:
        self._request("PUT", f"/v1/routines/{quote(routine_id, safe='')}", payload)
        # Hevy returns an update envelope. Re-read the saved routine for a stable result.
        return self.get_routine(routine_id)


class MockHevyClient:
    """In-memory, process-local mock. It never makes network requests or changes the fixture."""

    def __init__(self, fixture: str | Path):
        with open(fixture, encoding="utf-8") as stream:
            document = json.load(stream)
        rows = _object(document, "mock fixture").get("routines")
        if not isinstance(rows, list):
            raise SchemaError("Mock fixture requires a routines array.")
        self.routines = {row["id"]: row for row in rows}
        self.created_workouts = []
        self.workouts = {row["id"]: row for row in document.get("workouts", [])}
        self.templates = {row["id"]: row for row in document.get("exercise_templates", [])}
        for routine in rows:
            for exercise in routine["exercises"]:
                identifier = exercise["exercise_template_id"]
                self.templates.setdefault(identifier, {"id": identifier, "title": exercise.get("title", identifier)})
        self.created_routines = []

    def create_workout(self, payload: dict) -> dict:
        workout = json.loads(json.dumps(payload["workout"]))
        workout["id"] = f"mock-workout-{len(self.created_workouts) + 1}"
        self.created_workouts.append(workout)
        self.workouts[workout["id"]] = workout
        return json.loads(json.dumps(workout))

    def list_routines(self) -> list[dict]:
        return json.loads(json.dumps(list(self.routines.values())))

    def get_routine(self, routine_id: str) -> dict:
        if routine_id not in self.routines:
            raise HevyError("Mock routine was not found.")
        return json.loads(json.dumps(self.routines[routine_id]))

    def update_routine(self, routine_id: str, payload: dict) -> dict:
        if routine_id not in self.routines:
            raise HevyError("Mock routine was not found.")
        routine = {**self.routines[routine_id], **payload["routine"]}
        self.routines[routine_id] = json.loads(json.dumps(routine))
        return self.get_routine(routine_id)


    def get_workout(self, workout_id):
        if workout_id not in self.workouts:
            raise HevyError("Mock workout was not found.")
        return json.loads(json.dumps(self.workouts[workout_id]))

    def list_workouts(self, page=1, page_size=5):
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 10:
            raise HevyError("Invalid mock workout page.")
        rows = list(self.workouts.values())
        return {"page": page, "page_count": (len(rows)+page_size-1)//page_size,
                "workouts": json.loads(json.dumps(rows[(page-1)*page_size:page*page_size]))}

    def get_exercise_template(self, exercise_template_id):
        if exercise_template_id not in self.templates:
            raise HevyError("Mock exercise template was not found.")
        return json.loads(json.dumps(self.templates[exercise_template_id]))

    def list_exercise_templates(self, page=1, page_size=100):
        rows = list(self.templates.values())
        return {"page": page, "page_count": (len(rows)+page_size-1)//page_size,
                "exercise_templates": json.loads(json.dumps(rows[(page-1)*page_size:page*page_size]))}

    def create_routine(self, payload):
        routine = json.loads(json.dumps(payload["routine"]))
        routine["id"] = f"mock-routine-{len(self.created_routines)+1}"
        self.created_routines.append(routine)
        self.routines[routine["id"]] = routine
        return json.loads(json.dumps(routine))

    def update_workout(self, workout_id, payload):
        if workout_id not in self.workouts:
            raise HevyError("Mock workout was not found.")
        self.workouts[workout_id] = {**self.workouts[workout_id], **json.loads(json.dumps(payload["workout"]))}
        return self.get_workout(workout_id)
