"""Tool contracts and provider/local orchestration."""
import inspect
import re
import secrets
import sys
import threading
import types
from datetime import datetime, timezone
from functools import partial
from typing import get_args, get_origin

from .core import Problem, canonical, identifier, integer, text
from .google import MUTATIONS, PROVENANCE
from .plans import MAX_STEPS, PLAYLIST_BATCH, action

NAMES = """
list_accounts account_status list_channels get_channel_details authentication_status quota_status health_check
list_subscriptions list_playlists list_playlist_items list_liked_videos search_videos search_channels get_video_details get_channel_uploads
compare_accounts compare_subscriptions find_missing_subscriptions analyze_interests analyze_top_channels analyze_recent_interests suggest_channels suggest_videos detect_duplicates
import_takeout validate_takeout analyze_watch_history analyze_search_history get_interest_profile
create_playlist update_playlist add_video_to_playlist remove_video_from_playlist subscribe_channel unsubscribe_channel
playlist_batch
create_migration_plan preview_migration execute_migration migration_status migration_report
discover_weekly_preview discover_weekly_plan
""".split()
WRITE_ROUTES = set(MUTATIONS) | {"playlist_batch", "create_migration_plan", "execute_migration",
                                "discover_weekly_plan", "import_takeout"}
# One private, paired connection: linked SOURCE accounts can be read;
# Writes are limited to guarded private playlist actions on its pinned TARGET.
PAIRED_READ_NAMES = (
    "health_check", "list_accounts", "account_status", "authentication_status",
    "list_channels", "get_channel_details", "list_subscriptions", "list_playlists",
    "list_playlist_items", "list_liked_videos", "search_videos", "search_channels",
    "get_video_details", "get_channel_uploads",
)
PAIRED_WRITE_NAMES = ("ensure_private_playlist_video", "append_video_to_private_playlist")
SELECT = {
    "channels": "nextPageToken,items(id,snippet(title,description,defaultLanguage),contentDetails(relatedPlaylists(uploads)) )".replace(" ", ""),
    "subscriptions": "nextPageToken,items(id,snippet(title,channelId,resourceId(channelId)))",
    "playlists": "nextPageToken,items(id,snippet(title,description,channelId),status(privacyStatus))",
    "playlistItems": "nextPageToken,items(id,snippet(title,playlistId,resourceId(videoId),channelId))",
    "videos": "nextPageToken,items(id,snippet(title,description,channelId,channelTitle,defaultLanguage,defaultAudioLanguage,publishedAt),contentDetails(duration))",
    "search": "nextPageToken,items(id,snippet(title,description,channelId,channelTitle,publishedAt))",
}
DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def schema(annotation):
    if get_origin(annotation) is types.UnionType:
        return {"anyOf": [schema(item) for item in get_args(annotation)]}
    if get_origin(annotation) is list:
        return {"type": "array", "items": schema(get_args(annotation)[0])}
    return {"type": {str: "string", int: "integer", bool: "boolean", dict: "object",
                     type(None): "null"}[annotation]}


def matches(value, annotation):
    if get_origin(annotation) is types.UnionType:
        return any(matches(value, item) for item in get_args(annotation))
    if get_origin(annotation) is list:
        return isinstance(value, list) and all(matches(item, get_args(annotation)[0]) for item in value)
    return type(value) is annotation


def duration_seconds(value):
    match = DURATION.fullmatch(value) if isinstance(value, str) else None
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (int(number or 0) for number in match.groups())
    return 3600 * hours + 60 * minutes + seconds


class Tools:
    def __init__(self, store, accounts, google, takeout, plans, *, computed_diff=False):
        self.store = store
        self.accounts = accounts
        self.google = google
        self.takeout = takeout
        self.plans = plans
        self.computed_diff = computed_diff
        self.lock = threading.RLock()
        self.ready = False

    def catalog(self, *, principal=None):
        result = []
        names = NAMES if principal is None else (
            (*PAIRED_READ_NAMES, *PAIRED_WRITE_NAMES)
            if principal.single_video else ("automate_private_playlist",)
        )
        for name in names:
            method = self._handler(name, principal)
            params = inspect.signature(method).parameters
            writes = name in WRITE_ROUTES or (principal is not None and name not in PAIRED_READ_NAMES)
            result.append({"name": name, "description": inspect.getdoc(getattr(self, name)), "inputSchema": {
                "type": "object", "properties": {key: schema(arg.annotation) for key,arg in params.items()},
                "required": [key for key,arg in params.items() if arg.default is inspect.Parameter.empty],
                "additionalProperties": False}, "annotations": {"readOnlyHint": not writes,
                "destructiveHint": name in {"remove_video_from_playlist", "unsubscribe_channel"},
                "openWorldHint": writes or name.startswith(("list_", "search_", "get_"))}})
        return result

    def _handler(self, name, principal):
        if principal is None:
            if name in NAMES:
                return getattr(self, name)
        elif principal.single_video and name in PAIRED_READ_NAMES:
            return getattr(self, name)
        elif principal.single_video and name in PAIRED_WRITE_NAMES:
            return partial(getattr(self, name), principal)
        elif not principal.single_video and name == "automate_private_playlist":
            return partial(self.automate_private_playlist, principal)
        raise Problem("invalid_tool_call")

    def call(self, name, arguments, *, principal=None):
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise Problem("invalid_tool_call")
        fn = self._handler(name, principal)
        try:
            sig = inspect.signature(fn)
            bound = sig.bind(**arguments)
        except TypeError:
            raise Problem("invalid_arguments") from None
        if not all(matches(value, sig.parameters[key].annotation) for key,value in bound.arguments.items()):
            raise Problem("invalid_arguments")
        if name == "health_check" and not arguments.get("probe", False):
            return fn(**arguments)
        with self.lock:
            if principal is not None and principal.single_video and name in PAIRED_READ_NAMES:
                rows = [row for row in self.accounts.list()
                        if row["role"] == "SOURCE" or (
                            row["role"] == "TARGET"
                            and row["account_id"] == principal.account
                            and row["channel_id"] == principal.channel)]
                if name == "list_accounts":
                    report = self.list_accounts()
                    return {**report, "accounts": rows,
                            "status": "linked" if rows else "accounts_require_linking"}
                if "account_id" in bound.arguments and not any(
                        row["account_id"] == bound.arguments["account_id"] for row in rows):
                    raise Problem("managed_read_account_unavailable")
            return fn(**arguments)

    def check_paused(self, account):
        if account is None:
            raise Problem("needs_auth")
        self.accounts.load(account)

    def _read(self, account, resource, params, *, limit=50, page=None, cached=True):
        self.check_paused(account)
        limit = integer(limit, 1, 200)
        if page is not None:
            params = {**params, "pageToken": text(page, 512)}
        params = {**params, "fields": SELECT[resource]}
        key = canonical([resource, params, limit])
        token = self.accounts.token(account)
        if cached and (hit := self.store.cache_get(account, key, 60)):
            # Items and unmodified pagination cursor are retained together.
            return {**hit["items"], "fetched_at": hit["fetched_at"], "provenance": PROVENANCE}
        try:
            data = self.google.pages(resource, token, params, limit=limit)
        except Problem as exc:
            if exc.code != "needs_auth":
                raise
            token = self.accounts.token(account, force=True)
            data = self.google.pages(resource, token, params, limit=limit)
        fetched = self.store.now()
        if cached:
            self.store.cache_put(account, key, data, fetched)
        return {**data, "fetched_at": fetched, "provenance": PROVENANCE}

    def list_accounts(self):
        """Show linked channels and their user-selected roles."""
        rows = self.accounts.list()
        return {"accounts": rows, "status": "linked" if rows else "accounts_require_linking",
                "provenance": {"role": "user_label", "channel_id": "youtube_api", "account_id": "local"}}

    def account_status(self, account_id: str):
        """Return the account's role and pinned channel."""
        return {**self.accounts.status(account_id), "provenance": self.list_accounts()["provenance"]}

    def list_channels(self, account_id: str):
        """Read channels visible to the current grant."""
        return self._read(account_id, "channels", {"part": "snippet,contentDetails", "mine": "true"})

    def get_channel_details(self, account_id: str, channel_id: str):
        """Read channel metadata by exact ID."""
        return self._read(account_id, "channels", {"part": "snippet,contentDetails", "id": identifier(channel_id)})

    def authentication_status(self, account_id: str):
        """Check account authorization and pinned channel without exposing credentials."""
        row = self.accounts.load(account_id)
        if self.accounts.channel(self.accounts.token(account_id)) != row["channel_id"]:
            raise Problem("channel_mismatch")
        return {"status": "linked", **self.account_status(account_id)}

    def quota_status(self):
        """Return project-wide local Pacific-day quota estimates."""
        return self.store.quota()

    def health_check(self, probe: bool = False):
        """Check listener readiness and optionally probe fixed public Google Discovery."""
        info = {"status": "ready" if self.ready else "starting"}
        if probe:
            info["google_discovery"] = self.google.probe()
        return info

    def list_subscriptions(self, account_id: str, limit: int = 50, page: str | None = None):
        """List subscriptions for the linked account."""
        return self._read(account_id, "subscriptions", {"part": "snippet", "mine": "true"}, limit=limit, page=page)

    def list_playlists(self, account_id: str, limit: int = 50, page: str | None = None):
        """List playlists owned by the linked account."""
        return self._read(account_id, "playlists", {"part": "snippet,status", "mine": "true"}, limit=limit, page=page)

    def list_playlist_items(self, account_id: str, playlist_id: str, limit: int = 50, page: str | None = None):
        """List videos from a playlist with a continuation cursor."""
        return self._read(account_id, "playlistItems", {"part": "snippet", "playlistId": identifier(playlist_id)},
                          limit=limit, page=page)

    def list_liked_videos(self, account_id: str, limit: int = 50, page: str | None = None):
        """Return videos with a liked rating from the linked account."""
        return self._read(account_id, "videos", {"part": "snippet,contentDetails", "myRating": "like"},
                          limit=limit, page=page)

    def search_videos(self, account_id: str, query: str, limit: int = 25, page: str | None = None,
                      language: str | None = None, published_after: str | None = None):
        """Search for videos using explicit terms and preserve YouTube result order."""
        return self._search(account_id, "video", query, limit, page, language, published_after)

    def search_channels(self, account_id: str, query: str, limit: int = 25, page: str | None = None):
        """Search for channels using explicit terms and preserve YouTube result order."""
        return self._search(account_id, "channel", query, limit, page)

    def _search(self, account, kind, query, limit, page, language=None, published_after=None):
        params = {"part": "snippet", "type": kind, "q": text(query, 200)}
        if language:
            params["relevanceLanguage"] = text(language, 16)
        if published_after:
            params["publishedAfter"] = text(published_after, 40)
        return self._read(account, "search", params, limit=limit, page=page)

    def get_video_details(self, account_id: str, video_id: str):
        """Read video metadata and declared duration by ID."""
        return self._read(account_id, "videos", {"part": "snippet,contentDetails", "id": identifier(video_id)})

    def get_channel_uploads(self, account_id: str, channel_id: str, limit: int = 50, page: str | None = None):
        """Resolve the uploads playlist, then list its items."""
        channels = self.get_channel_details(account_id, channel_id)["items"]
        if not channels:
            raise Problem("not_found")
        upload = channels[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        if not upload:
            raise Problem("not_found")
        return self.list_playlist_items(account_id, upload, limit, page)

    def compare_accounts(self, source_account_id: str, target_account_id: str):
        """Display SOURCE and TARGET account records side by side."""
        left = self.account_status(source_account_id)
        right = self.account_status(target_account_id)
        if (left["role"], right["role"]) != ("SOURCE", "TARGET"):
            raise Problem("role_mismatch")
        return {"source": left, "target": right}

    def compare_subscriptions(self, source_account_id: str, target_account_id: str, limit: int = 100):
        """Return separate subscription pages. Enable computed_diff for ID comparison."""
        self.compare_accounts(source_account_id, target_account_id)
        left = self.list_subscriptions(source_account_id, limit)
        right = self.list_subscriptions(target_account_id, limit)
        return {"source": left, "target": right}

    def find_missing_subscriptions(self, source_account_id: str, target_account_id: str):
        """Compare exact subscription IDs across fully read bounded lists when enabled."""
        if not self.computed_diff:
            raise Problem("computed_diff_disabled")
        groups = self.compare_subscriptions(source_account_id, target_account_id, 200)
        if any(group["next_page"] for group in groups.values()):
            raise Problem("comparison_incomplete")
        def ids(rows):
            return [identifier(row.get("snippet", {}).get("resourceId", {}).get("channelId")) for row in rows["items"]]
        target = set(ids(groups["target"]))
        return {"channel_ids": list(dict.fromkeys(cid for cid in ids(groups["source"]) if cid not in target)),
                "provenance": {"channel_ids": "youtube_api_ids_local_set_difference"}}

    def _profile(self, profile_id, *, days=None, kind=None):
        return self.takeout.profile(identifier(profile_id), days=days, kind=kind)

    def analyze_interests(self, profile_id: str):
        """Return local Takeout term frequencies and explicit preferences."""
        data = self._profile(profile_id)
        return {key: data[key] for key in ("terms", "preferences", "sample_count", "timestamp_warnings", "disclosure", "provenance")}

    def analyze_top_channels(self, profile_id: str):
        """Return local Takeout watch channel frequencies."""
        data = self._profile(profile_id, kind="watch")
        return {key: data[key] for key in ("channels", "sample_count", "timestamp_warnings", "disclosure", "provenance")}

    def analyze_recent_interests(self, profile_id: str, days: int = 90):
        """Return terms and channel frequencies over a bounded recent Takeout window."""
        data = self._profile(profile_id, days=integer(days, 1, 3650))
        return {key: data[key] for key in ("terms", "channels", "sample_count", "timestamp_warnings", "disclosure", "provenance")}

    def suggest_channels(self, profile_id: str, account_id: str | None = None, query: str | None = None):
        """Show local inputs and optionally search YouTube for an explicit query."""
        local = self.analyze_interests(profile_id)
        return {"local_profile": local, **({"youtube": self.search_channels(account_id, query)} if query else {})}

    def suggest_videos(self, profile_id: str, account_id: str | None = None, query: str | None = None):
        """Show local inputs and optionally search YouTube for an explicit query."""
        local = self.analyze_interests(profile_id)
        return {"local_profile": local, **({"youtube": self.search_videos(account_id, query)} if query else {})}

    def detect_duplicates(self, profile_id: str):
        """Find repeated exact video IDs in local Takeout history."""
        data = self._profile(profile_id)
        return {key: data[key] for key in ("duplicates", "disclosure", "provenance")}

    def import_takeout(self, import_id: str):
        """Import a trusted staged upload. Repeated calls deduplicate events."""
        return self.takeout.process(import_id, apply=True)

    def validate_takeout(self, import_id: str):
        """Report metadata for a trusted staged upload."""
        return self.takeout.process(import_id)

    def analyze_watch_history(self, profile_id: str, days: int | None = None):
        """Analyze local watch history with an optional bounded recent window."""
        return self._profile(profile_id, days=integer(days, 1, 3650) if days is not None else None, kind="watch")

    def analyze_search_history(self, profile_id: str, days: int | None = None):
        """Analyze local search history with an optional bounded recent window."""
        return self._profile(profile_id, days=integer(days, 1, 3650) if days is not None else None, kind="search")

    def get_interest_profile(self, profile_id: str):
        """Show the Takeout profile and field-level provenance notice."""
        return self._profile(profile_id)

    def _write(self, name, account, params, dry_run, plan_id, digest):
        self.plans.target(account)
        if dry_run:
            return self.plans.create(account, [action(name, {key: value for key,value in params.items() if value is not None})])
        if not plan_id or not digest:
            raise Problem("approval_required")
        plan = self.plans.preview(plan_id)
        if plan["account_id"] != account or len(plan["steps"]) != 1 or plan["steps"][0]["action"] != name:
            raise Problem("plan_action_mismatch")
        if any(value is not None for value in params.values()) and (
            action(name, {key: value for key,value in params.items() if value is not None}) != plan["steps"][0]
        ):
            raise Problem("plan_action_mismatch")
        return self.plans.execute(plan_id, account, digest, expect="write")

    def create_playlist(self, account_id: str, title: str | None = None, description: str | None = None,
                        privacy: str | None = None, dry_run: bool = True,
                        plan_id: str | None = None, digest: str | None = None):
        """Plan playlist creation or consume the corresponding admin-approved plan."""
        return self._write("create_playlist", account_id, {"title": title, "description": description,
                           "privacy": privacy}, dry_run, plan_id, digest)

    def update_playlist(self, account_id: str, playlist_id: str | None = None, title: str | None = None,
                        description: str | None = None, privacy: str | None = None, dry_run: bool = True,
                        plan_id: str | None = None, digest: str | None = None):
        """Plan a TARGET-owned playlist update or execute its approved plan."""
        return self._write("update_playlist", account_id, {"playlist_id": playlist_id, "title": title,
                           "description": description, "privacy": privacy}, dry_run, plan_id, digest)

    def add_video_to_playlist(self, account_id: str, playlist_id: str | None = None, video_id: str | None = None,
                              dry_run: bool = True, plan_id: str | None = None, digest: str | None = None):
        """Plan a deduplicated playlist addition or execute its approved plan."""
        return self._write("add_video_to_playlist", account_id, {"playlist_id": playlist_id, "video_id": video_id},
                           dry_run, plan_id, digest)

    def playlist_batch(self, account_id: str, video_ids: list[str], playlist_id: str | None = None,
                       title: str | None = None):
        """Preview one private TARGET playlist batch for admin approval. Supply either playlist_id or a new title."""
        return self.plans.create_playlist_batch(account_id, video_ids, playlist_id=playlist_id, title=title)

    def ensure_private_playlist_video(self, principal, /, title: str, video_id: str, dry_run: bool = False):
        """Create a private playlist with one video, or verify its exact existing content without writing."""
        try:
            return self.plans.playlist_once(principal, title, video_id, dry_run=dry_run)
        except Problem as exc:
            return {"status": "uncertain" if exc.ambiguous else "stopped", "reason": exc.code}

    def append_video_to_private_playlist(self, principal, /, playlist_id: str, video_id: str, dry_run: bool = False):
        """Append one video to the pinned TARGET's private playlist, or verify it is already present."""
        ref = "append_" + secrets.token_hex(16)
        outcome = "internal_error"
        try:
            try:
                result = self.plans.append_private_video(principal, playlist_id, video_id, dry_run=dry_run)
            except Problem as exc:
                result = {"status": "uncertain" if exc.ambiguous else "stopped", "reason": exc.code}
            outcome = result["status"]
            return {**result, "ref": ref}
        finally:
            utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            print(f"YOUTUBE_MCP ts={utc} stage=playlist_append role=TARGET ref={ref} outcome={outcome}",
                  file=sys.stderr)

    def automate_private_playlist(self, principal, /, video_ids: list[str], playlist_id: str | None = None,
                                  title: str | None = None, dry_run: bool = True, operation_key: str | None = None):
        """Preview or execute a private playlist batch on the operator-bound TARGET. Writes require an operation key."""
        return self.plans.automate(principal, video_ids, playlist_id=playlist_id, title=title,
                                   dry_run=dry_run, operation_key=operation_key)

    def remove_video_from_playlist(self, account_id: str, playlist_id: str | None = None,
                                   playlist_item_id: str | None = None, dry_run: bool = True,
                                   plan_id: str | None = None, digest: str | None = None):
        """Plan an exact playlist-item removal requiring an admin destruction checkbox."""
        return self._write("remove_video_from_playlist", account_id, {"playlist_id": playlist_id,
                           "playlist_item_id": playlist_item_id}, dry_run, plan_id, digest)

    def subscribe_channel(self, account_id: str, channel_id: str | None = None, dry_run: bool = True,
                          plan_id: str | None = None, digest: str | None = None):
        """Plan a deduplicated subscription or execute its approved plan."""
        return self._write("subscribe_channel", account_id, {"channel_id": channel_id}, dry_run, plan_id, digest)

    def unsubscribe_channel(self, account_id: str, subscription_id: str | None = None, dry_run: bool = True,
                            plan_id: str | None = None, digest: str | None = None):
        """Plan exact subscription removal requiring an admin destruction checkbox."""
        return self._write("unsubscribe_channel", account_id, {"subscription_id": subscription_id},
                           dry_run, plan_id, digest)

    def create_migration_plan(self, source_account_id: str, target_account_id: str,
                              channel_ids: list[str] | None = None, playlist_id: str | None = None,
                              video_ids: list[str] | None = None, playlist_title: str | None = None):
        """Create an add-only plan from explicit channel/video IDs and playlist selection."""
        self.plans.target(target_account_id)
        self.compare_accounts(source_account_id, target_account_id)
        channel_ids, video_ids = channel_ids or [], video_ids or []
        if len(channel_ids) + len(video_ids) + bool(playlist_title) > MAX_STEPS:
            raise Problem("plan_step_limit")
        if (playlist_id and playlist_title) or (video_ids and not (playlist_id or playlist_title)):
            raise Problem("playlist_selection_required")
        steps = [action("subscribe_channel", {"channel_id": cid}) for cid in dict.fromkeys(channel_ids)]
        if playlist_title:
            create_at = len(steps)
            steps.append(action("create_playlist", {"title": playlist_title}))
            steps.extend({"action": "add_video_to_playlist", "playlist_from": create_at, "video_id": identifier(vid)}
                         for vid in dict.fromkeys(video_ids))
        elif playlist_id:
            steps.extend(action("add_video_to_playlist", {"playlist_id": playlist_id, "video_id": vid})
                         for vid in dict.fromkeys(video_ids))
        return self.plans.create(target_account_id, steps, source=source_account_id, kind="migration")

    def preview_migration(self, plan_id: str):
        """Show the exact immutable plan, digest and approval state."""
        return self.plans.preview(plan_id)

    def execute_migration(self, account_id: str, plan_id: str, digest: str | None = None, dry_run: bool = True):
        """Preview or execute an admin-approved migration, Discover Weekly or playlist batch plan."""
        self.plans.target(account_id)
        plan = self.plans.preview(plan_id)
        if plan["account_id"] != account_id or plan["kind"] not in {"migration", "discover", PLAYLIST_BATCH}:
            raise Problem("plan_action_mismatch")
        if dry_run:
            return plan
        if not digest:
            raise Problem("approval_required")
        return self.plans.execute(plan_id, account_id, digest, expect=plan["kind"])

    def migration_status(self, plan_id: str):
        """Show plan status and progress from the durable operation journal."""
        plan = self.plans.preview(plan_id)
        return {key: plan[key] for key in ("plan_id", "status", "progress", "expires_at", "operations")}

    def migration_report(self, plan_id: str, reconcile: bool = False):
        """Report results, optionally checking an uncertain operation without writing."""
        return self.plans.reconcile(plan_id) if reconcile else self.plans.preview(plan_id)

    def discover_weekly_preview(self, profile_id: str, account_id: str, query: str, count: int = 10,
                                language: str | None = None, min_seconds: int = 0, max_seconds: int = 3600,
                                exclude_likely_shorts: bool = True, max_known_channels: int | None = None,
                                max_new_channels: int | None = None, since_days: int = 7):
        """Filter explicitly requested recent YouTube results with selected constraints."""
        profile = self._profile(profile_id)
        count = integer(count, 1, 24)
        low, high = integer(min_seconds, 0, 86400), integer(max_seconds, 1, 86400)
        if low > high:
            raise Problem("invalid_duration_range")
        known_limit = integer(max_known_channels, 0, 24) if max_known_channels is not None else count
        new_limit = integer(max_new_channels, 0, 24) if max_new_channels is not None else count
        after = datetime.fromtimestamp(self.store.now() - integer(since_days, 1, 90)*86400, timezone.utc).isoformat()
        found = self.search_videos(account_id, query, 50, language=language, published_after=after)
        ids = list(dict.fromkeys(identifier(item.get("id", {}).get("videoId")) for item in found["items"]))
        details = self._read(account_id, "videos", {"part": "snippet,contentDetails", "id": ",".join(ids)}) if ids else {"items": []}
        index = {row["id"]: row for row in details["items"]}
        known = {row["channel_id"] for row in profile["channels"] if row["channel_id"]}
        results, counts = [], [0,0]
        for vid in ids:
            row = index.get(vid)
            if not row:
                continue
            seconds = duration_seconds(row.get("contentDetails", {}).get("duration"))
            if seconds is None or not low <= seconds <= high:
                continue
            short = "likely_short" if seconds <= 180 else "unknown"
            if exclude_likely_shorts and short == "likely_short":
                continue
            item = row.get("snippet", {})
            code = item.get("defaultAudioLanguage") or item.get("defaultLanguage")
            if language and (not code or code.split("-")[0].lower() != language.split("-")[0].lower()):
                continue
            group = int(item.get("channelId") not in known)
            if counts[group] >= (known_limit, new_limit)[group]:
                continue
            counts[group] += 1
            results.append({"video": row, "shorts_heuristic": short,
                            "channel_group": "new_to_sample" if group else "known_to_sample"})
            if len(results) >= count:
                break
        return {"local_profile": self.analyze_interests(profile_id), "videos": results, "youtube_next_page": found["next_page"],
                "provenance": {"video": "youtube_api", "shorts_heuristic": "local_duration_filter",
                               "channel_group": "direct_channel_id_match_to_takeout"}}

    def discover_weekly_plan(self, profile_id: str, account_id: str, video_ids: list[str],
                             playlist_id: str | None = None, playlist_title: str | None = None):
        """Plan additions using the IDs selected after preview. Existing items are preserved."""
        self.plans.target(account_id)
        self._profile(profile_id)
        if not video_ids or len(video_ids) > 24 or bool(playlist_id) == bool(playlist_title):
            raise Problem("playlist_selection_required")
        ids = list(dict.fromkeys(identifier(video) for video in video_ids))
        if playlist_id:
            steps = [action("add_video_to_playlist", {"playlist_id": playlist_id, "video_id": video}) for video in ids]
        else:
            steps = [action("create_playlist", {"title": playlist_title})]
            steps.extend({"action": "add_video_to_playlist", "playlist_from": 0, "video_id": video} for video in ids)
        return self.plans.create(account_id, steps, kind="discover", profile=profile_id)
