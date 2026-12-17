"""Exact approval, persistent one-shot execution and bounded reconciliation."""
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from .core import Problem, canonical, decode, identifier, text
from .store import PLAYLIST_ONCE, append_scope

DESTRUCTIVE = frozenset({"remove_video_from_playlist", "unsubscribe_channel"})
ADDING = frozenset({"create_playlist", "add_video_to_playlist", "subscribe_channel"})
MAX_STEPS = 25
PLAYLIST_BATCH = "playlist_batch"
MANAGED_BATCH = "managed_playlist_batch"
OPERATION_KEY = re.compile(r"v1\.([1-9][0-9]{9})\.[a-f0-9]{32}")


@dataclass(frozen=True)
class ManagedPrincipal:
    channel: str
    single_video: bool = False
    account: str | None = None


def action(name, params):
    if name in {"create_playlist", "update_playlist"}:
        privacy = params.get("privacy", "private")
        if privacy not in ("private", "unlisted", "public"):
            raise Problem("invalid_privacy")
        result = {"title": text(params.get("title"), 150),
                  "description": text(params.get("description", ""), 5000, empty=True),
                  "privacy": privacy}
        if name == "update_playlist":
            result["playlist_id"] = identifier(params.get("playlist_id"))
    else:
        fields = {"add_video_to_playlist": ("playlist_id", "video_id"),
                  "remove_video_from_playlist": ("playlist_id", "playlist_item_id"),
                  "subscribe_channel": ("channel_id",),
                  "unsubscribe_channel": ("subscription_id",)}[name]
        result = {key: identifier(params.get(key)) for key in fields}
    return {"action": name, **result}


class Plans:
    def __init__(self, store, accounts, google, *, enabled=False, managed_writes=False):
        self.store = store
        self.accounts = accounts
        self.google = google
        self.enabled = enabled
        self.managed_writes = managed_writes

    def target(self, account):
        row = self.accounts.load(account)
        if row["role"] != "TARGET":
            raise Problem("source_read_only")
        return row

    def create_playlist_batch(self, account, video_ids, *, playlist_id=None, title=None):
        with self.accounts.guard(account):
            target = self.target(account)
            steps = self._batch_steps(video_ids, playlist_id, title)
            self._batch_preflight(target, steps[0])
            return self.create(account, steps, kind=PLAYLIST_BATCH)

    @staticmethod
    def _batch_steps(video_ids, playlist_id, title):
        if (playlist_id is None) == (title is None):
            raise Problem("playlist_selection_required")
        if not isinstance(video_ids, list) or not video_ids:
            raise Problem("video_ids_required")
        ids = list(dict.fromkeys(identifier(video) for video in video_ids))
        if len(ids) + (title is not None) > MAX_STEPS:
            raise Problem("plan_step_limit")
        if title is not None:
            return [action("create_playlist", {"title": title}), *(
                {"action": "add_video_to_playlist", "playlist_from": 0, "video_id": video} for video in ids
            )]
        playlist_id = identifier(playlist_id)
        return [action("add_video_to_playlist", {"playlist_id": playlist_id, "video_id": video}) for video in ids]

    def _batch_preflight(self, target, first_step):
        token = self.accounts.token(target["account_id"])
        if self.accounts.channel(token) != target["channel_id"]:
            raise Problem("channel_mismatch")
        if first_step["action"] == "create_playlist":
            self._unused_batch_title(token, target["channel_id"], first_step["title"])
        else:
            self._owned_playlist(token, first_step["playlist_id"], target["channel_id"], private=True)
        return token

    def automate(self, principal, video_ids, *, playlist_id, title, dry_run, operation_key):
        if not isinstance(principal, ManagedPrincipal):
            raise Problem("invalid_tool_call")
        targets = [row for row in self.accounts.list()
                   if row["role"] == "TARGET" and row["channel_id"] == principal.channel]
        if len(targets) != 1:
            raise Problem("managed_target_unavailable")
        account = targets[0]["account_id"]
        steps = self._batch_steps(video_ids, playlist_id, title)
        with self.accounts.guard(account):
            target = self.target(account)
            if target["channel_id"] != principal.channel:
                raise Problem("managed_target_changed")
            if dry_run:
                if operation_key is not None:
                    raise Problem("operation_key_not_allowed")
                token = self._batch_preflight(target, steps[0])
                self._check_batch_videos(token, steps)
                return {"status": "preview", "steps": steps}
            match = OPERATION_KEY.fullmatch(operation_key) if isinstance(operation_key, str) else None
            if not match:
                raise Problem("invalid_operation_key")
            scope = ("target_automation", principal.channel, operation_key)
            input_digest = hashlib.sha256(canonical(steps).encode()).hexdigest()
            existing = self.store.claim_managed(scope, input_digest, account, int(match[1]), enabled=self.enabled)
            if existing is not None:
                return self._managed_replay(scope, *existing)
            try:
                self._batch_preflight(target, steps[0])
                plan = self.create(account, steps, kind=MANAGED_BATCH, authority=scope)
                result = self.execute(plan["plan_id"], account, plan["digest"], expect=MANAGED_BATCH, authority=scope)
            except Problem as exc:
                result = {"status": "stopped", "reason": exc.code}
            return self.store.finish_managed(scope, self._managed_receipt(result))

    def _paired_target(self, principal):
        if not isinstance(principal, ManagedPrincipal) or not principal.single_video:
            raise Problem("invalid_tool_call")
        targets = [row for row in self.accounts.list()
                   if row["role"] == "TARGET" and row["channel_id"] == principal.channel]
        if len(targets) != 1:
            raise Problem("managed_target_unavailable")
        account = targets[0]["account_id"]
        if principal.account is not None and principal.account != account:
            raise Problem("managed_target_changed")
        return account

    def playlist_once(self, principal, title, video_id, *, dry_run=False):
        if not isinstance(title, str) or title != title.strip():
            raise Problem("invalid_text")
        steps = self._batch_steps([video_id], None, title)
        title, video_id = steps[0]["title"], steps[1]["video_id"]
        account = self._paired_target(principal)
        digest = hashlib.sha256(canonical(steps).encode()).hexdigest()
        key = hashlib.sha256(canonical([account, title, video_id]).encode()).hexdigest()
        scope = (PLAYLIST_ONCE, principal.channel, key)
        with self.accounts.guard(account):
            target = self.target(account)
            if target["channel_id"] != principal.channel:
                raise Problem("managed_target_changed")
            token = self.accounts.token(account)
            if self.accounts.channel(token) != principal.channel:
                raise Problem("channel_mismatch")
            prior = self.store.playlist_once_record(scope)
            if prior and prior[0]:
                playlist_id, serialized, plan_id, append_key = prior
                try:
                    receipt = decode(serialized) if serialized else self.preview(plan_id, authority=scope)
                except Problem as exc:
                    if exc.code != "plan_not_found":
                        raise
                    receipt = {}
                states = [op["status"] for op in receipt.get("operations", [])]
                if (not dry_run and append_key == append_scope(principal.channel, account, playlist_id, video_id)[2]
                        and receipt.get("status") in {"stopped", "uncertain"}
                        and len(states) == 2 and states[0] in {"applied", "uncertain"}
                        and states[1] == "not_run"):
                    # The original plan never reached the video send.
                    # Use the persistent append claim to guard the recovery insert.
                    append = self.append_private_video(principal, playlist_id, video_id, dry_run=False, title=title,
                                                       combined_scope=scope)
                    if append["status"] in {"stopped", "uncertain"}:
                        return {"status": append["status"], "reason": append["reason"]}
                return self._verify_registered_playlist(scope, account, token, title, video_id, playlist_id,
                                                        uncertainty=receipt.get("status") not in {"completed", "verified"},
                                                        dry_run=dry_run)
            _, matching = self._batch_titles(token, principal.channel, title)
            if matching:
                if len(matching) != 1:
                    return {"status": "stopped", "reason": "playlist_title_conflict"}
                return self._verify_once(token, principal.channel, title, video_id, matching[0],
                                         uncertainty=prior is not None)
            if prior is not None:
                return {"status": "uncertain", "reason": "playlist_outcome_unverified"}
            self._check_batch_videos(token, steps)
            if dry_run:
                return {"status": "preview", "steps": steps}
            existing = self.store.claim_managed(scope, digest, account, None, enabled=self.managed_writes)
            if existing is not None:
                return {"status": "uncertain", "reason": "playlist_outcome_unverified"}
            try:
                plan = self.create(account, steps, kind=MANAGED_BATCH, authority=scope)
                result = self.execute(plan["plan_id"], account, plan["digest"], expect=MANAGED_BATCH, authority=scope)
            except Problem as exc:
                result = {"status": "stopped", "reason": exc.code}
            self.store.finish_managed(scope, self._managed_receipt(result))
            created = result.get("created_playlist_id")
            if result["status"] == "completed":
                if created:
                    return self._verify_registered_playlist(scope, account, token, title, video_id, created,
                                                            uncertainty=True)
                return {"status": "uncertain", "reason": "playlist_outcome_unverified"}
            return {key: result[key] for key in ("status", "reason", "progress", "operations") if key in result}

    def append_private_video(self, principal, playlist_id, video_id, *, dry_run, title=None, combined_scope=None):
        playlist_id, video_id = identifier(playlist_id), identifier(video_id)
        account = self._paired_target(principal)
        scope = append_scope(principal.channel, account, playlist_id, video_id)
        with self.accounts.guard(account):
            target = self.target(account)
            if target["channel_id"] != principal.channel:
                raise Problem("managed_target_changed")
            token = self.accounts.token(account)
            if self.accounts.channel(token) != principal.channel:
                raise Problem("channel_mismatch")
            before = self._ordered_playlist(token, playlist_id, principal.channel, title=title)
            if title is not None and before not in ([], [video_id]):
                raise Problem("playlist_contents_conflict")
            receipt = {"playlist_id": playlist_id, "video_id": video_id, "privacy": "private",
                       "channel_id": principal.channel, "url": f"https://www.youtube.com/playlist?list={playlist_id}"}
            if video_id in before:
                if combined_scope is not None and not dry_run:
                    self.store.record_playlist_once_evidence(combined_scope, account, playlist_id, video_id)
                return {**receipt, "status": "already_present", "position": before.index(video_id)}
            if title is None and self.store.append_recorded(scope, account):
                return {**receipt, "status": "uncertain", "reason": "append_outcome_unverified"}
            position = len(before)
            if dry_run:
                return {**receipt, "status": "preview", "position": position}
            if self.store.claim_managed(scope, scope[2], account, None, enabled=self.managed_writes,
                                        playlist_id=playlist_id):
                return {**receipt, "status": "uncertain", "reason": "append_outcome_unverified"}
            self.store.invalidate_playlist_items(account, playlist_id)
            body = {"snippet": {"playlistId": playlist_id, "position": position,
                                "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
            try:
                self.google.mutation("add_video_to_playlist", token, {"part": "snippet"}, body)
            except Problem as exc:
                if not exc.ambiguous:
                    return self.store.finish_managed(scope, {**receipt, "status": "stopped", "reason": exc.code})
            try:
                after = self._ordered_playlist(token, playlist_id, principal.channel, title=title)
            except Problem:
                after = None
            result = ({**receipt, "status": "appended", "position": position} if after == [*before, video_id] else
                      {**receipt, "status": "uncertain", "reason": "append_outcome_unverified"})
            return self.store.finish_managed(scope, result)

    def _ordered_playlist(self, token, playlist_id, channel, *, title=None):
        self._owned_playlist(token, playlist_id, channel, private=True, title=title,
                             wait_visible=title is not None)
        if title is not None:
            return self._playlist_entries(token, playlist_id)
        page = self.google.pages("playlistItems", token, {"part": "contentDetails", "playlistId": playlist_id},
                                 limit=5000, max_pages=100, strict_cursor=True)
        if page["next_page"]:
            raise Problem("dedupe_incomplete")
        entries = []
        for row in self._rows(page):
            content = row.get("contentDetails")
            if not isinstance(content, dict):
                raise Problem("provider_response_invalid")
            entries.append(identifier(content.get("videoId")))
        return entries

    def _verify_once(self, token, channel, title, video_id, playlist_id, *, uncertainty, registered=False):
        try:
            return self._verify_one(token, channel, title, video_id, playlist_id, registered=registered)
        except Problem as exc:
            refused = exc.code in {"target_resource_not_owned", "playlist_private_required", "playlist_title_mismatch"}
            status = "uncertain" if not refused and (uncertainty or exc.ambiguous) else "stopped"
            return {"status": status, "reason": exc.code}

    def _verify_registered_playlist(self, scope, account, token, title, video_id, playlist_id, *,
                                    uncertainty, dry_run=False):
        result = self._verify_once(token, scope[1], title, video_id, playlist_id,
                                   uncertainty=uncertainty, registered=True)
        if result["status"] == "verified" and not dry_run:
            self.store.record_playlist_once_evidence(scope, account, playlist_id, video_id, verified=True)
        return result

    def _playlist_entries(self, token, playlist_id):
        page = self.google.pages("playlistItems", token, {"part": "snippet,contentDetails",
                                                          "playlistId": playlist_id},
                                 limit=2, max_pages=2, strict_cursor=True)
        if page["next_page"] or len(page["items"]) > 1:
            raise Problem("playlist_contents_conflict")
        entries = []
        for row in self._rows(page):
            content = row.get("contentDetails")
            if not isinstance(content, dict):
                raise Problem("provider_response_invalid")
            entries.append(identifier(content.get("videoId")))
        return entries

    def _verify_one(self, token, channel, title, video_id, playlist_id, *, registered):
        self._owned_playlist(token, playlist_id, channel, private=True, title=title, wait_visible=True)
        entries = self._playlist_entries(token, playlist_id)
        if registered and not entries:
            raise Problem("playlist_outcome_unverified", ambiguous=True)
        if entries != [video_id]:
            raise Problem("playlist_contents_conflict")
        return {"status": "verified", "playlist_id": playlist_id, "channel_id": channel,
                "title": title, "privacy": "private", "video_ids": [video_id],
                "url": "https://www.youtube.com/playlist?list=" + playlist_id}

    @staticmethod
    def _managed_receipt(result):
        safe = ("status", "reason", "progress", "operations", "created_playlist_id")
        return {key: result[key] for key in safe if key in result}

    def _managed_replay(self, scope, uid, result, playlist_id):
        if result is not None:
            return result
        if uid is None:
            return {"status": "in_progress"}
        try:
            plan = self.preview(uid, authority=scope)
        except Problem:
            return {"status": "uncertain", "reason": "operation_state_unavailable"}
        if plan["status"] in {"approved", "executing"}:
            return {"status": "in_progress"}
        if playlist_id is not None:
            plan["created_playlist_id"] = identifier(playlist_id)
        return self._managed_receipt(plan)

    def create(self, account, steps, *, source=None, kind="write", profile=None, authority=None):
        row = self.target(account)
        if kind == MANAGED_BATCH:
            if authority is None or row["channel_id"] != authority[1] or source or profile:
                raise Problem("managed_target_changed")
            if any(step["action"] not in {"create_playlist", "add_video_to_playlist"} for step in steps):
                raise Problem("invalid_migration_action")
        elif authority is not None:
            raise Problem("plan_kind_mismatch")
        if source and self.accounts.load(source)["role"] != "SOURCE":
            raise Problem("source_role_required")
        if not 1 <= len(steps) <= MAX_STEPS:
            raise Problem("plan_step_limit")
        if kind != "write" and any(step["action"] not in ADDING for step in steps):
            raise Problem("invalid_migration_action")
        uid = secrets.token_hex(16)
        expires = int(self.store.now()) + 900
        data = {"plan_id": uid, "account_id": account, "channel_id": row["channel_id"], "role": "TARGET",
                "credential_revision": row["revision"], "kind": kind, "source_account_id": source,
                "source_role": "SOURCE" if source else None, "profile_id": profile, "expires_at": expires, "steps": steps}
        if authority is not None:
            data["authority"] = authority
        doc = canonical(data)
        digest = hashlib.sha256(doc.encode()).hexdigest()
        with self.store.transaction() as db:
            count = db.execute("""SELECT COUNT(*) FROM plans WHERE account=? AND expires>?
                               AND EXISTS(SELECT 1 FROM managed_operations WHERE plan=plans.id)=?""",
                               (account, self.store.now(), authority is not None)).fetchone()[0]
            if count >= 100:
                raise Problem("plan_limit")
            status = "approved" if authority is not None else "pending"
            db.execute("INSERT INTO plans(id,account,data,digest,expires,status) VALUES(?,?,?,?,?,?)",
                       (uid, account, doc, digest, expires, status))
            if authority is not None:
                input_digest = hashlib.sha256(canonical(steps).encode()).hexdigest()
                bound = db.execute("""UPDATE managed_operations SET plan=? WHERE principal=? AND channel=?
                                   AND operation_key=? AND account=? AND input_digest=?
                                   AND plan IS NULL AND result IS NULL""",
                                   (uid, *authority, account, input_digest))
                if bound.rowcount != 1:
                    raise Problem("managed_operation_unavailable")
            if source or profile:
                db.execute("INSERT INTO plan_sources VALUES(?,?)", (uid,source or profile))
        return self.preview(uid, authority=authority)

    def _read(self, db, uid, *, authority=None):
        identifier(uid)
        row = db.execute("SELECT data,digest,status,progress,account,expires FROM plans WHERE id=?", (uid,)).fetchone()
        if not row:
            raise Problem("plan_not_found")
        doc, digest, status, progress, account, expires = row
        plan = decode(doc)
        if (not hmac.compare_digest(hashlib.sha256(doc.encode()).hexdigest(), digest)
            or (plan["plan_id"], plan["account_id"], plan["expires_at"]) != (uid, account, expires)):
            raise Problem("plan_integrity")
        if plan["kind"] == MANAGED_BATCH:
            if (authority is None or plan.get("authority") != list(authority)
                    or plan["channel_id"] != authority[1]):
                raise Problem("plan_not_found")
        elif authority is not None:
            raise Problem("plan_not_found")
        return {**plan, "digest": digest, "status": status, "progress": progress}

    def preview(self, uid, *, authority=None):
        with self.store.transaction() as db:
            plan = self._read(db, uid, authority=authority)
            plan["operations"] = [{"step": idx, "status": state} for idx,state in
                                  db.execute("SELECT step,state FROM journal WHERE plan=? ORDER BY step", (uid,))]
            if plan["kind"] in {PLAYLIST_BATCH, MANAGED_BATCH}:
                statuses = {op["step"]: op["status"] for op in plan["operations"]}
                plan["operations"] = [{"step": index, "status": statuses.get(index, "not_run")}
                                      for index in range(len(plan["steps"]))]
        plan.pop("credential_revision")
        plan.pop("authority", None)
        if plan["expires_at"] <= self.store.now() and plan["status"] in {"pending", "approved"}:
            plan["status"] = "expired"
        return plan

    def _check(self, plan, target, digest):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest) or not hmac.compare_digest(plan["digest"], digest):
            raise Problem("plan_digest_mismatch")
        if plan["expires_at"] <= self.store.now():
            raise Problem("plan_expired")
        if (plan["role"], plan["account_id"], plan["channel_id"], plan["credential_revision"]) != (
            target["role"], target["account_id"], target["channel_id"], target["revision"]
        ):
            raise Problem("plan_target_changed")

    def approve(self, uid, digest, confirmed_steps):
        initial = self.preview(uid)
        with self.accounts.guard(initial["account_id"]):
            target = self.target(initial["account_id"])
            with self.store.transaction() as db:
                plan = self._read(db, uid)
                self._check(plan, target, digest)
                if not self.enabled:
                    raise Problem("writes_disabled")
                if plan["status"] != "pending":
                    raise Problem("plan_already_handled")
                required = [i for i, step in enumerate(plan["steps"]) if step["action"] in DESTRUCTIVE]
                if (not isinstance(confirmed_steps, list) or any(type(i) is not int for i in confirmed_steps)
                    or sorted(confirmed_steps) != required):
                    raise Problem("destructive_confirmation_required")
                db.execute("UPDATE plans SET status='approved' WHERE id=?", (uid,))
        return self.preview(uid)

    def execute(self, uid, account, digest, *, expect=None, authority=None):
        with self.accounts.guard(account):
            target = self.target(account)
            scoped = authority is not None and authority[0] == PLAYLIST_ONCE
            if not (self.managed_writes if scoped else self.enabled):
                raise Problem("writes_disabled")
            with self.store.transaction() as db:
                plan = self._read(db, uid, authority=authority)
                self._check(plan, target, digest)
                if expect is not None and expect != plan["kind"]:
                    raise Problem("plan_kind_mismatch")
                if authority is not None and not db.execute("""SELECT 1 FROM managed_operations
                        WHERE principal=? AND channel=? AND operation_key=? AND plan=? AND result IS NULL""",
                        (*authority, uid)).fetchone():
                    raise Problem("managed_operation_unavailable")
                batch = plan["kind"] in {PLAYLIST_BATCH, MANAGED_BATCH}
                already_executed = batch and plan["status"] in {"completed", "stopped", "uncertain"}
                if not already_executed and plan["status"] != "approved":
                    raise Problem("approval_required" if plan["status"] == "pending" else "plan_already_handled")
                if not already_executed:
                    db.execute("UPDATE plans SET status='executing' WHERE id=?", (uid,))
            if already_executed:
                return self.preview(uid, authority=authority)
            outputs = {}
            confirmed_playlist_id = None
            for index, step in enumerate(plan["steps"]):
                sending = False
                video_present = False
                combined_append = scoped and index == 1
                required_title = plan["steps"][0]["title"] if combined_append else None
                try:
                    token = self.accounts.token(account)
                    self._check(plan, self.target(account), digest)
                    if combined_append and self.accounts.channel(token) != target["channel_id"]:
                        raise Problem("channel_mismatch")
                    if batch and index == 0:
                        self._check_batch_videos(token, plan["steps"])
                    if "playlist_from" in step:
                        step = {**step, "playlist_id": outputs[step["playlist_from"]]}
                        if combined_append:
                            self._owned_playlist(token, step["playlist_id"], target["channel_id"],
                                                 private=True, title=required_title, wait_visible=True)
                            entries = self._playlist_entries(token, step["playlist_id"])
                            if entries not in ([], [step["video_id"]]):
                                raise Problem("playlist_contents_conflict")
                            video_present = bool(entries)
                            if video_present:
                                self.store.record_playlist_once_evidence(authority, account, step["playlist_id"],
                                                                         step["video_id"])
                    batch_create = batch and step["action"] == "create_playlist"
                    if batch_create:
                        if step["privacy"] != "private":
                            raise Problem("playlist_private_required")
                        seen_playlists = self._unused_batch_title(token, target["channel_id"], step["title"])
                        prepared = {"part": "snippet,status"}, self._playlist_body(step)
                    else:
                        prepared = self.prepare(step, token, target["channel_id"], private=batch,
                                                wait_visible=combined_append, title=required_title)
                        if combined_append and prepared is None and not video_present:
                            self.store.record_playlist_once_evidence(authority, account, step["playlist_id"],
                                                                     step["video_id"])
                    if not combined_append and self.accounts.channel(token) != target["channel_id"]:
                        raise Problem("channel_mismatch")
                    if batch:
                        self._check(plan, self.target(account), digest)
                    if video_present or prepared is None or isinstance(prepared, str):
                        if isinstance(prepared, str):
                            outputs[index] = prepared
                        self._record(uid, index, "skipped")
                        continue
                    video_scope = None
                    if combined_append:
                        playlist_id = step["playlist_id"]
                        video_scope = append_scope(target["channel_id"], account, playlist_id, step["video_id"])
                        if self.store.claim_managed(video_scope, video_scope[2], account, None,
                                                    enabled=self.managed_writes, playlist_id=playlist_id):
                            raise Problem("append_outcome_unverified", ambiguous=True)
                    self._record(uid, index, "sending")
                    sending = True
                    result = self.google.mutation(step["action"], token, *prepared)
                    if video_scope is not None:
                        self.store.finish_managed(video_scope, {"status": "applied"})
                    if step["action"] == "create_playlist":
                        try:
                            outputs[index] = identifier(result.get("id"))
                        except Problem:
                            raise Problem("provider_response_invalid", ambiguous=True) from None
                        if batch_create:
                            if outputs[index] in seen_playlists:
                                raise Problem("provider_response_invalid", ambiguous=True)
                            if scoped:
                                self._record(uid, index, "sending", created_id=outputs[index])
                            try:
                                self._owned_playlist(token, outputs[index], target["channel_id"],
                                                     private=True, title=step["title"], wait_visible=scoped)
                            except Problem as exc:
                                if scoped and exc.code in {"target_resource_not_owned", "playlist_private_required",
                                                           "playlist_title_mismatch"}:
                                    raise
                                raise Problem(exc.code, ambiguous=True) from None
                    created_id = outputs[index] if batch_create and authority is not None else None
                    self._record(uid, index, "applied", created_id=created_id)
                    if batch_create:
                        confirmed_playlist_id = outputs[index]
                except Problem as exc:
                    state = "uncertain" if exc.ambiguous else "failed"
                    if scoped and index == 1 and not sending:
                        state = "not_run"
                    self._record(uid, index, state)
                    self._finish(uid, "uncertain" if exc.ambiguous else "stopped")
                    if exc.code == "needs_auth" and authority is None:
                        raise
                    return self._execution_result(uid, confirmed_playlist_id, authority=authority, reason=exc.code)
                except Exception:
                    state = "uncertain" if sending else "failed"
                    if scoped and index == 1 and not sending:
                        state = "not_run"
                    self._record(uid, index, state)
                    self._finish(uid, "uncertain" if sending else "stopped")
                    return self._execution_result(uid, confirmed_playlist_id, authority=authority, reason="internal_error")
            self._finish(uid, "completed")
            return self._execution_result(uid, confirmed_playlist_id, authority=authority)

    def _execution_result(self, uid, confirmed_playlist_id, *, authority, **details):
        if confirmed_playlist_id is not None:
            details["created_playlist_id"] = confirmed_playlist_id
        return {**self.preview(uid, authority=authority), **details}

    def _record(self, uid, index, status, *, created_id=None):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO journal SELECT ?,?,? WHERE EXISTS(SELECT 1 FROM plans WHERE id=?)",
                       (uid,index,status,uid))
            if status in {"applied", "skipped"}:
                db.execute("UPDATE plans SET progress=? WHERE id=?", (index+1,uid))
            if created_id is not None:
                self.store.record_created_playlist(db, uid, created_id)
            if index == 0 and status == "failed":
                db.execute("UPDATE managed_operations SET append_reserved=0 WHERE plan=? AND append_reserved=1",
                           (uid,))

    def _finish(self, uid, status):
        with self.store.transaction() as db:
            db.execute("UPDATE plans SET status=? WHERE id=?", (status,uid))

    def _owned_playlist(self, token, playlist_id, channel, *, private=False, title=None, wait_visible=False):
        params = {"part": "snippet,status", "id": playlist_id}
        rows = self._rows(self.google.get("playlists", token, params))
        if wait_visible and not rows:
            for delay in (0.25, 0.5):
                self.google.sleep(delay)
                rows = self._rows(self.google.get("playlists", token, params))
                if rows:
                    break
            else:
                raise Problem("playlist_visibility_unverified", ambiguous=True)
        if private and len(rows) > 1:
            raise Problem("provider_response_invalid")
        for row in rows:
            snippet = row.get("snippet")
            if row.get("id") == playlist_id and isinstance(snippet, dict) and snippet.get("channelId") == channel:
                status = row.get("status")
                if private and (not isinstance(status, dict) or status.get("privacyStatus") != "private"):
                    raise Problem("playlist_private_required")
                if title is not None and snippet.get("title") != title:
                    raise Problem("playlist_title_mismatch")
                return row
        raise Problem("target_resource_not_owned")

    def _find_playlist(self, token, step):
        data = self.google.pages("playlists", token, {"part": "snippet,status", "mine": "true"}, limit=200)
        results = [identifier(item.get("id")) for item in data["items"]
                   if item.get("snippet", {}).get("title") == step["title"]
                   and item.get("snippet", {}).get("description", "") == step["description"]
                   and item.get("status", {}).get("privacyStatus") == step["privacy"]]
        if len(results) > 1:
            raise Problem("ambiguous_duplicate")
        if data["next_page"]:
            raise Problem("dedupe_incomplete")
        return results[0] if results else None

    def _unused_batch_title(self, token, channel, title):
        seen, matching = self._batch_titles(token, channel, title)
        if matching:
            raise Problem("playlist_title_conflict")
        return seen

    def _batch_titles(self, token, channel, title):
        data = self.google.pages("playlists", token, {"part": "snippet", "mine": "true"}, limit=200, max_pages=4,
                                 strict_cursor=True)
        if data["next_page"]:
            raise Problem("dedupe_incomplete")
        seen = set()
        matching = []
        for item in data["items"]:
            playlist_id = identifier(item.get("id"))
            snippet = item.get("snippet")
            if (playlist_id in seen or not isinstance(snippet, dict) or snippet.get("channelId") != channel
                    or not isinstance(snippet.get("title"), str)):
                raise Problem("provider_response_invalid")
            if snippet["title"] == title:
                matching.append(playlist_id)
            seen.add(playlist_id)
        return seen, matching

    def _check_batch_videos(self, token, steps):
        ids = [identifier(step.get("video_id")) for step in steps if step["action"] == "add_video_to_playlist"]
        response = self.google.get("videos", token, {"part": "id", "id": ",".join(ids),
                                                     "fields": "items(id),nextPageToken"})
        found = [identifier(item.get("id")) for item in self._rows(response)]
        if "nextPageToken" in response or len(found) != len(set(found)) or set(found) - set(ids):
            raise Problem("provider_response_invalid")
        if set(found) != set(ids):
            raise Problem("batch_video_unavailable")

    def prepare(self, step, token, channel, *, private=False, wait_visible=False, title=None):
        name = step["action"]
        if name == "create_playlist":
            duplicate = self._find_playlist(token, step)
            if duplicate:
                return duplicate
            return {"part": "snippet,status"}, self._playlist_body(step)
        if name == "update_playlist":
            existing = self._owned_playlist(token, step["playlist_id"], channel)
            body = self._playlist_body(step)
            for key in ("tags", "defaultLanguage"):
                if key in existing["snippet"]:
                    body["snippet"][key] = existing["snippet"][key]
            return {"part": "snippet,status"}, {"id": step["playlist_id"], **body}
        if name in {"add_video_to_playlist", "remove_video_from_playlist"}:
            pid = step["playlist_id"]
            self._owned_playlist(token, pid, channel, private=private, wait_visible=wait_visible, title=title)
            if name == "add_video_to_playlist":
                response = self.google.get("playlistItems", token, {"part": "id", "playlistId": pid, "videoId": step["video_id"]})
                if self._rows(response):
                    return None
                return {"part": "snippet"}, {"snippet": {"playlistId": pid,
                    "resourceId": {"kind": "youtube#video", "videoId": step["video_id"]}}}
            iid = step["playlist_item_id"]
            response = self.google.get("playlistItems", token, {"part": "snippet", "id": iid})
            if not self._rows(response):
                return None
            if not any(row.get("id") == iid and row.get("snippet", {}).get("playlistId") == pid
                       for row in response["items"]):
                raise Problem("target_resource_not_owned")
            return {"id": iid}, None
        if name == "subscribe_channel":
            cid = step["channel_id"]
            response = self.google.get("subscriptions", token, {"part": "id", "mine": "true", "forChannelId": cid})
            if self._rows(response):
                return None
            return {"part": "snippet"}, {"snippet": {"resourceId": {"kind": "youtube#channel", "channelId": cid}}}
        sid = step["subscription_id"]
        response = self.google.get("subscriptions", token, {"part": "snippet", "id": sid})
        if not self._rows(response):
            return None
        if not any(row.get("id") == sid and row.get("snippet", {}).get("channelId") == channel
                   for row in response["items"]):
            raise Problem("target_resource_not_owned")
        return {"id": sid}, None

    @staticmethod
    def _rows(response):
        rows = response.get("items")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise Problem("provider_response_invalid")
        return rows

    @staticmethod
    def _playlist_body(step):
        return {"snippet": {"title": step["title"], "description": step["description"]},
                "status": {"privacyStatus": step["privacy"]}}

    def reconcile(self, uid):
        result = self.preview(uid)
        if result["status"] != "uncertain":
            return result
        index = next((item["step"] for item in result["operations"] if item["status"] == "uncertain"), None)
        step = result["steps"][index] if index is not None else None
        batch = result["kind"] == PLAYLIST_BATCH
        if batch and step and (step["action"] == "create_playlist" or "playlist_from" in step):
            return {**result, "reconciliation": "manual_review_required"}
        target = self.target(result["account_id"])
        token = self.accounts.token(result["account_id"])
        if result["channel_id"] != target["channel_id"] or self.accounts.channel(token) != target["channel_id"]:
            raise Problem("channel_mismatch")
        if step is None:
            return {**result, "reconciliation": "no_uncertain_step"}
        if "playlist_from" in step:
            pid = self._find_playlist(token, result["steps"][step["playlist_from"]])
            if not pid:
                return {**result, "reconciliation": "playlist_not_found"}
            step = {**step, "playlist_id": pid}
        if step["action"] == "update_playlist":
            row = self._owned_playlist(token, step["playlist_id"], target["channel_id"])
            observed = row["snippet"].get("title") == step["title"] and row["snippet"].get("description", "") == step["description"] and row["status"].get("privacyStatus") == step["privacy"]
        else:
            evidence = self.prepare(step, token, target["channel_id"], private=batch)
            observed = evidence is None or isinstance(evidence, str)
        return {**result, "reconciliation": "desired_state_observed" if observed else "desired_state_not_observed"}
