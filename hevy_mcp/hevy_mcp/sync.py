"""Conservative, deterministic sync plan and checked routine writes."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

from .errors import SchemaError, SyncBlocked

ROUTINE_READ_KEYS = {"id", "title", "folder_id", "notes", "updated_at", "created_at", "exercises"}
EXERCISE_READ_KEYS = {"index", "title", "exercise_template_id", "superset_id", "rest_seconds", "notes", "sets"}
SET_READ_KEYS = {"index", "type", "weight_kg", "reps", "rep_range", "distance_meters", "duration_seconds", "rpe", "custom_metric"}
SET_WRITE_KEYS = ("type", "weight_kg", "reps", "distance_meters", "duration_seconds", "custom_metric", "rep_range")
EXERCISE_WRITE_KEYS = ("exercise_template_id", "superset_id", "rest_seconds", "notes")
TARGET_KEYS = ("weight_kg", "reps", "rep_range")


def _dict(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise SchemaError(f"Expected {label} to be an object.")
    return value


def _exercises(routine: dict) -> list[dict]:
    rows = routine.get("exercises")
    if not isinstance(rows, list):
        raise SchemaError(f"Routine {routine.get('title', '?')} has no valid exercises array.")
    return [_dict(row, "exercise") for row in rows]


def _sets(exercise: dict) -> list[dict]:
    rows = exercise.get("sets")
    if not isinstance(rows, list):
        raise SchemaError("An exercise has no valid sets array.")
    return [_dict(row, "set") for row in rows]


def _index(routine: dict) -> dict[str, dict]:
    result = {}
    for exercise in _exercises(routine):
        template_id = exercise.get("exercise_template_id")
        if not isinstance(template_id, str) or not template_id:
            raise SyncBlocked(f"Routine {routine.get('title', '?')} has an exercise without a template ID.")
        if template_id in result:
            raise SyncBlocked(f"Routine {routine.get('title', '?')} contains duplicate exercise template ID {template_id}.")
        result[template_id] = exercise
    return result


def _targets(exercise: dict) -> list[dict]:
    return [{key: item.get(key) for key in TARGET_KEYS} for item in _sets(exercise)]


def _fingerprint(*routines: dict) -> str:
    raw = json.dumps(routines, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _safe_put(routine: dict) -> dict:
    """Map documented GET fields into documented PUT fields, failing on possible data loss."""
    if set(routine) - ROUTINE_READ_KEYS:
        raise SyncBlocked("Destination routine contains unrecognized settings; update blocked to prevent data loss.")
    if not {"folder_id", "exercises"}.issubset(routine):
        raise SyncBlocked("Hevy omitted routine settings needed for a safe PUT; update blocked.")
    if not isinstance(routine.get("title"), str):
        raise SchemaError("Destination routine title is missing.")
    exercises = []
    for exercise_position, exercise in enumerate(_exercises(routine), start=1):
        if set(exercise) - EXERCISE_READ_KEYS:
            raise SyncBlocked("Destination exercise contains unrecognized settings; update blocked.")
        if not set(EXERCISE_WRITE_KEYS).issubset(exercise):
            raise SyncBlocked("Hevy omitted exercise settings needed for a safe PUT; update blocked.")
        if not isinstance(exercise.get("exercise_template_id"), str):
            raise SchemaError("Destination exercise template ID is missing.")
        mapped = {key: exercise.get(key) for key in EXERCISE_WRITE_KEYS}
        if mapped["rest_seconds"] is not None:
            try:
                mapped["rest_seconds"] = int(mapped["rest_seconds"])
            except (TypeError, ValueError):
                raise SyncBlocked("Hevy returned an invalid rest timer; update blocked.") from None
        mapped["sets"] = []
        for set_position, item in enumerate(_sets(exercise), start=1):
            if set(item) - SET_READ_KEYS:
                raise SyncBlocked("Destination set contains unrecognized settings; update blocked.")
            missing_keys = sorted(set(SET_WRITE_KEYS) - {"rep_range"} - set(item))
            if missing_keys:
                raise SyncBlocked(
                    "Hevy omitted set settings needed for a safe PUT "
                    f"at exercise position {exercise_position}, set position {set_position} (1-based): "
                    f"{', '.join(missing_keys)}; update blocked."
                )
            if item.get("rpe") is not None:
                raise SyncBlocked("Destination has RPE values that Hevy's documented routine PUT cannot preserve.")
            if "type" not in item:
                raise SchemaError("Destination set type is missing.")
            mapped["sets"].append({
                key: item.get(key)
                for key in SET_WRITE_KEYS
                if key not in ("rep_range", "custom_metric") or item.get(key) is not None
            })
        exercises.append(mapped)
    payload = {"title": routine["title"], "folder_id": routine["folder_id"], "exercises": exercises}
    # GET may omit routine notes. Do not turn an unknown value into a clearing PUT.
    if "notes" in routine:
        payload["notes"] = routine["notes"]
    return {"routine": payload}


def plan_sync(source_a: dict, source_b: dict, destination: dict) -> dict:
    ids = [row.get("id") for row in (source_a, source_b, destination)]
    if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != 3:
        raise SyncBlocked("Source and destination routines must have three distinct valid IDs.")
    a, b, full = map(_index, (source_a, source_b, destination))
    conflicts: list[dict] = []
    changes: list[dict] = []
    skipped: list[dict] = []
    candidate = deepcopy(destination)
    candidate_index = _index(candidate)
    for template_id, target in full.items():
        options = [(label, source[template_id]) for label, source in (("A", a), ("B", b)) if template_id in source]
        if not options:
            skipped.append({"exercise_template_id": template_id, "reason": "Only in Full Workout"})
            continue
        if len(options) == 2 and (
            _targets(options[0][1]) != _targets(options[1][1])
            or [s.get("type") for s in _sets(options[0][1])] != [s.get("type") for s in _sets(options[1][1])]
        ):
            conflicts.append({"exercise_template_id": template_id, "exercise": target.get("title"), "routine_a": _targets(options[0][1]), "routine_b": _targets(options[1][1])})
            continue
        label, source = options[0]
        old_sets, new_sets = _sets(target), _sets(source)
        if len(old_sets) != len(new_sets) or [s.get("type") for s in old_sets] != [s.get("type") for s in new_sets]:
            conflicts.append({"exercise_template_id": template_id, "exercise": target.get("title"), "reason": "Set count or set types differ; matching is ambiguous."})
            continue
        old, new = _targets(target), _targets(source)
        if old != new:
            changes.append({"exercise_template_id": template_id, "exercise": target.get("title"), "source": "A and B" if len(options) == 2 else label, "old": old, "new": new})
            for target_set, source_set in zip(_sets(candidate_index[template_id]), new_sets):
                for key in TARGET_KEYS:
                    target_set[key] = deepcopy(source_set.get(key))
    source_only = sorted((set(a) | set(b)) - set(full))
    blockers = []
    try:
        payload = _safe_put(candidate)
    except (SyncBlocked, SchemaError) as exc:
        payload = None
        blockers.append(str(exc))
    return {
        "destination_id": destination["id"],
        "preview_token": _fingerprint(source_a, source_b, destination),
        "changes": changes,
        "conflicts": conflicts,
        "blockers": blockers,
        "source_only_exercise_ids": source_only,
        "preserved_full_only": skipped,
        "can_apply": bool(changes) and not conflicts and not blockers,
        "_payload": payload,
    }


def public_preview(plan: dict) -> dict:
    return {key: value for key, value in plan.items() if not key.startswith("_")}


def find_named(client, names: tuple[str, str, str]) -> tuple[dict, dict, dict]:
    rows = client.list_routines()
    resolved = []
    for name in names:
        matches = [row for row in rows if isinstance(row.get("title"), str) and row["title"].strip().casefold() == name.strip().casefold()]
        if len(matches) != 1:
            raise SyncBlocked(f"Expected one routine named {name!r}; found {len(matches)}. Use exact routine titles or IDs.")
        resolved.append(client.get_routine(matches[0]["id"]))
    return tuple(resolved)


def preview(client, names: tuple[str, str, str]) -> dict:
    return public_preview(plan_sync(*find_named(client, names)))


def apply(client, names: tuple[str, str, str], preview_token: str) -> dict:
    routines = find_named(client, names)
    plan = plan_sync(*routines)
    if preview_token != plan["preview_token"]:
        raise SyncBlocked("Routines changed since preview. Preview again before applying.")
    if not plan["can_apply"]:
        raise SyncBlocked("Sync cannot apply: no changes, conflicts, or unsafe routine fields. Review the preview.")
    # The destination is always the third routine. Source IDs are never passed to PUT.
    updated = client.update_routine(plan["destination_id"], plan["_payload"])
    return {"applied": True, "destination_id": plan["destination_id"], "changes": plan["changes"], "updated_routine": updated}
