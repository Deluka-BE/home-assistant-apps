"""Device consent and on-disk grants. Only safe account metadata crosses MCP."""
import os
import secrets
import sys
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .core import VERSION, Problem, canonical, decode, http_status, identifier, integer, text
from .store import private_directory

SCOPES = {role: "https://www.googleapis.com/auth/youtube" + suffix
          for role, suffix in (("SOURCE", ".readonly"), ("TARGET", ""))}
VERIFY_URLS = {"https://www.google.com/device", "https://google.com/device",
               "https://www.google.com/device/", "https://google.com/device/",
               "https://www.youtube.com/activate", "https://youtube.com/activate"}

LINK_CODES = frozenset({
    "ok", "request_rejected", "invalid_form", "invalid_content_length", "body_limit", "incomplete_request",
    "upload_timeout", "unknown_role", "oauth_configuration_required", "invalid_id", "needs_auth",
    "role_immutable", "device_flow_limit", "oauth_dns_failed", "oauth_connect_failed", "oauth_timeout",
    "oauth_tls_failed", "oauth_protocol_error", "oauth_response_unreadable", "oauth_response_invalid",
    "oauth_invalid_client", "oauth_unauthorized_client", "oauth_invalid_scope", "oauth_invalid_request",
    "oauth_restricted_client", "access_denied", "admin_policy_enforced", "org_internal",
    "oauth_rate_limited", "oauth_provider_4xx", "oauth_provider_5xx", "authorization_pending", "slow_down",
    "expired_token", "invalid_grant", "oauth_unavailable", "unexpected_oauth_scope", "invalid_text",
    "invalid_integer", "needs_channel", "channel_identity_ambiguous", "channel_mismatch",
    "channel_already_linked", "provider_forbidden", "provider_response_invalid", "provider_unavailable",
    "provider_quota", "local_quota_exhausted", "provider_rejected", "not_found", "grant_save_failed",
})
LINK_STAGES = {"form_read", "device_request", "waiting", "token_poll", "token_validate", "channel_check", "save"}


@dataclass(frozen=True)
class LinkDiagnostic:
    ref: str
    role: str
    stage: str
    code: str
    http: int | None


class LinkProblem(Problem):
    def __init__(self, diagnostic):
        super().__init__(diagnostic.code, status=diagnostic.http)
        self.diagnostic = diagnostic


class LinkAttempt:
    def __init__(self, role):
        self.role = role if type(role) is str and role in SCOPES else "unknown"
        self.ref = "link_" + secrets.token_hex(16)

    def event(self, stage, outcome, code="ok", status=None):
        if stage not in LINK_STAGES or outcome not in {"ok", "waiting", "error"}:
            raise ValueError("invalid_link_log_event")
        code = code if type(code) is str and code in LINK_CODES else "request_rejected"
        status = http_status(status)
        utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        http = f" http={status}" if status is not None else ""
        sys.stderr.write(f"YOUTUBE_MCP ts={utc} version={VERSION} role={self.role} stage={stage} outcome={outcome} "
                         f"ref={self.ref} code={code}{http}\n")
        return LinkDiagnostic(self.ref, self.role, stage, code, status)

    def expired(self, expired_roles, stage="waiting", status=None):
        diagnostic = self.event(stage, "error", "expired_token", status)
        expired_roles[self.role] = diagnostic
        return diagnostic

    @contextmanager
    def step(self, stage, *, status=None, report_ok=True):
        try:
            yield
        except LinkProblem:
            raise
        except Problem as exc:
            if exc.code == "csrf":
                raise
            code = "oauth_invalid_client" if exc.code == "invalid_client" else exc.code
            raise LinkProblem(self.event(stage, "error", code, exc.http_status)) from None
        except Exception as exc:
            code = "grant_save_failed" if stage == "save" and isinstance(exc, OSError) else "request_rejected"
            raise LinkProblem(self.event(stage, "error", code)) from None
        else:
            if report_ok:
                self.event(stage, "ok", status=status)


class Accounts:
    def __init__(self, root, key, store, google, client_id="", client_secret="", forget_local=lambda _: None):
        self.root = private_directory(Path(root))
        self.fernet = Fernet(key)
        self.store = store
        self.google = google
        self.client_id = client_id
        self.client_secret = client_secret
        self.forget_local = forget_local
        self.device_lock = threading.RLock()
        self.lock = threading.RLock()
        self.locks = {}
        self.channel_name_retry = {}

    @contextmanager
    def guard(self, account):
        identifier(account)
        with self.lock:
            lock = self.locks.setdefault(account, threading.RLock())
        with lock:
            yield

    def _path(self, account):
        return self.root / identifier(account) / "grant"

    def oauth_project_editable(self):
        # Preserve grants even when the current client cannot decrypt or load them.
        return not any(self.root.iterdir())

    def save(self, row):
        self._write_secret(self._path(row["account_id"]), row)

    def _write_secret(self, path, row):
        private_directory(path.parent)
        tmp = path.with_name("pending-" + secrets.token_hex(8))
        try:
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                file.write(self.fernet.encrypt(canonical(row).encode()))
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)

    def load(self, account):
        path = self._path(account)
        if self.store.forgotten(account):
            raise Problem("needs_auth")
        try:
            with path.open("rb") as file:
                blob = file.read(32769)
            if len(blob) > 32768:
                raise ValueError
            row = decode(self.fernet.decrypt(blob))
            valid = row["account_id"] == account and row["client_id"] == self.client_id
        except (OSError, InvalidToken, ValueError, KeyError, TypeError):
            raise Problem("needs_auth") from None
        if not valid:
            raise Problem("needs_auth")
        return row

    def list(self):
        rows = []
        for path in sorted(self.root.iterdir()):
            if path.is_dir() and not path.is_symlink():
                with suppress(Problem):
                    rows.append(self.status(path.name))
        return rows

    def status(self, account):
        row = self.load(account)
        details = {key: row[key] for key in ("account_id", "role", "channel_id")}
        if row.get("channel_name"):
            details["channel_name"] = row["channel_name"]
        return details

    def start(self, role, account=None, *, sessions, owner):
        with self.device_lock:
            with sessions.device_flows(owner) as (flows, _):
                intent = (owner, role, account)
                existing = next((uid for uid, flow in flows.items()
                                 if (flow["owner"], flow["role"], flow["account"]) == intent), None)
                attempt = flows[existing]["attempt"] if existing else LinkAttempt(role)
                if not existing:
                    attempt.event("form_read", "ok")
                with attempt.step("device_request", report_ok=False):
                    if not isinstance(role, str) or role not in SCOPES or not self.client_id or not self.client_secret:
                        raise Problem("oauth_configuration_required")
                    if account and self.load(account)["role"] != role:
                        raise Problem("role_immutable")
                    if existing:
                        return {"flow_id": existing, "poll_interval": flows[existing]["interval"]}
                    if len(flows) >= 5 or (not account and len(self.list()) >= 16):
                        raise Problem("device_flow_limit")
            return self._request_device(role, account, sessions, owner, attempt)

    def _request_device(self, role, account, sessions, owner, attempt):
        with attempt.step("device_request", report_ok=False):
            now = sessions.now()
            payload = self.google.oauth("device", {"client_id": self.client_id, "scope": SCOPES[role]})
            try:
                url = payload.get("verification_uri", payload.get("verification_url"))
                if not isinstance(url, str) or url not in VERIFY_URLS:
                    raise Problem("oauth_response_invalid")
                device_code = text(payload.get("device_code"), 4096)
                user_code = text(payload.get("user_code"), 80)
                if not all(code.isascii() and code.isprintable() for code in (device_code, user_code)):
                    raise Problem("oauth_response_invalid")
                expires_in = integer(payload.get("expires_in"), 1, 3600)
                wait = integer(payload.get("interval", 5), 1, 120)
            except Problem:
                raise Problem("oauth_response_invalid", status=200) from None
            with sessions.device_flows(owner) as (flows, expired_roles):
                expiry = now + expires_in
                received = sessions.now()
                if received >= expiry:
                    attempt.event("device_request", "ok", status=200)
                    raise LinkProblem(attempt.expired(expired_roles))
                flow_id = secrets.token_hex(16)
                flows[flow_id] = {"owner": owner, "role": role, "account": account, "code": device_code,
                                  "verification_url": url, "user_code": user_code, "status": "device_started",
                                  "next": received + wait, "interval": wait, "expires": expiry, "attempt": attempt,
                                  "last_poll": ("authorization_pending", None)}
                expired_roles.pop(role, None)
                attempt.event("device_request", "ok", status=200)
                attempt.event("waiting", "waiting", "authorization_pending")
                return {"flow_id": flow_id, "poll_interval": wait}

    @staticmethod
    def _owned_flow(flows, owner, flow_id):
        flow = flows.get(flow_id)
        if not flow or flow["owner"] != owner:
            raise Problem("expired_token")
        return flow

    def poll(self, flow_id, *, sessions, owner):
        with self.device_lock:
            with sessions.device_flows(owner) as (flows, _):
                identifier(flow_id)
                flow = self._owned_flow(flows, owner, flow_id)
                attempt = flow["attempt"]
                now = sessions.now()
                if now < flow["next"]:
                    if flow["status"] == "device_started":
                        flow["status"] = "authorization_pending"
                    return {"status": "authorization_pending", "poll_after": max(1, int(flow["next"] - now)),
                            "flow_id": flow_id}
                flow["next"] = now + flow["interval"]
                fields = {"client_id": self.client_id, "client_secret": self.client_secret,
                          "device_code": flow["code"], "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}
                del flow
            with attempt.step("token_poll", report_ok=False):
                try:
                    payload = self.google.oauth("token", fields)
                except Problem as exc:
                    with sessions.device_flows(owner) as (flows, expired_roles):
                        flow = self._owned_flow(flows, owner, flow_id)
                        if exc.code in {"authorization_pending", "slow_down", "oauth_unavailable"}:
                            if exc.code != "authorization_pending":
                                flow["interval"] += 5
                                flow["next"] = now + flow["interval"]
                            observation = (exc.code, exc.http_status)
                            last_code, _ = flow["last_poll"]
                            if exc.code == "oauth_unavailable" and observation != flow["last_poll"]:
                                attempt.event("token_poll", "error", *observation)
                            elif exc.code != "oauth_unavailable" and exc.code != last_code:
                                attempt.event("token_poll", "waiting", *observation)
                            flow["last_poll"] = observation
                            flow["status"] = exc.code
                            return {"status": exc.code, "poll_after": flow["interval"], "flow_id": flow_id}
                        del flows[flow_id]
                        if exc.code == "expired_token":
                            raise LinkProblem(attempt.expired(expired_roles, "token_poll", exc.http_status)) from None
                    raise
                finally:
                    del fields
                with sessions.device_flows(owner) as (flows, _):
                    flow = self._owned_flow(flows, owner, flow_id)
                    relink, role, expiry = flow["account"], flow["role"], flow["expires"]
                    del flows[flow_id], flow
                attempt.event("token_poll", "ok", status=200)
            account = relink or secrets.token_hex(16)
            with self.guard(account):
                with attempt.step("token_validate", status=200):
                    previous = self.load(account) if relink else {}
                    row = {**previous, "account_id": account, "role": role, "client_id": self.client_id,
                           "revision": secrets.token_hex(16)}
                    try:
                        self._apply_tokens(row, payload, require_scope=True)
                    except Problem as exc:
                        raise Problem(exc.code, status=200) from None
                with attempt.step("channel_check"):
                    with sessions.device_flows(owner) as (_, expired_roles):
                        if sessions.now() >= expiry:
                            raise LinkProblem(attempt.expired(expired_roles, "channel_check"))
                    channel, name = self.channel_profile(row["access_token"])
                    if previous and channel != previous["channel_id"]:
                        raise Problem("channel_mismatch")
                    if any(other["channel_id"] == channel and other["account_id"] != account
                           for other in self.list()):
                        raise Problem("channel_already_linked")
                    row["channel_id"] = channel
                    if name:
                        row["channel_name"] = name
                with attempt.step("save"):
                    with sessions.device_flows(owner) as (_, expired_roles):
                        if sessions.now() >= expiry:
                            raise LinkProblem(attempt.expired(expired_roles, "save"))
                        self.save(row)
                return {"status": "linked", "ref": attempt.ref,
                        **{key: row[key] for key in ("account_id", "role", "channel_id")}}

    def backfill_target_name(self):
        with self.lock:
            now = self.store.now()
            unknown = [row["account_id"] for row in self.list()
                       if row["role"] == "TARGET" and not row.get("channel_name")]
            self.channel_name_retry = {account: self.channel_name_retry[account] for account in unknown
                                       if self.channel_name_retry.get(account, now) > now}
            account = next((account for account in unknown if account not in self.channel_name_retry), None)
            if account is None:
                return
            self.channel_name_retry[account] = now + 60
        with self.guard(account):
            try:
                channel, name = self.channel_profile(self.token(account, prune_invalid=False))
                current = self.load(account)
                if name and current["role"] == "TARGET" and current["channel_id"] == channel:
                    self.save({**current, "channel_name": name})
            except (Problem, OSError):
                return

    def channel(self, token):
        return self._channel_row(token, "id")[0]

    def channel_profile(self, token):
        channel, row = self._channel_row(token, "id,snippet")
        snippet = row.get("snippet")
        name = snippet.get("title") if isinstance(snippet, dict) else None
        if name is not None:
            name = text(name, 200)
        return channel, name

    def _channel_row(self, token, part):
        page = self.google.pages("channels", token, {"part": part, "mine": "true"}, limit=2)
        if not page["items"]:
            raise Problem("needs_channel")
        if len(page["items"]) != 1 or page["next_page"]:
            raise Problem("channel_identity_ambiguous")
        try:
            return identifier(page["items"][0].get("id")), page["items"][0]
        except Problem:
            raise Problem("needs_channel") from None

    def _apply_tokens(self, row, payload, *, require_scope=False):
        scope = payload.get("scope")
        if (scope is not None or require_scope) and (
            not isinstance(scope, str) or set(scope.split()) != {SCOPES[row["role"]]}
        ):
            raise Problem("unexpected_oauth_scope")
        row["access_token"] = text(payload.get("access_token"), 4096)
        row["refresh_token"] = text(payload.get("refresh_token", row.get("refresh_token")), 4096)
        row["last_verified"] = self.store.now()
        row["expires"] = self.store.now() + integer(payload.get("expires_in"), 1, 86400)

    def token(self, account, *, force=False, prune_invalid=True):
        with self.guard(account):
            row = self.load(account)
            if force or row["expires"] <= self.store.now() + 60:
                try:
                    payload = self.google.oauth("token", {"client_id": self.client_id,
                        "client_secret": self.client_secret, "refresh_token": row["refresh_token"],
                        "grant_type": "refresh_token"})
                    previous = row["refresh_token"]
                    self._apply_tokens(row, payload)
                except Problem as exc:
                    if exc.code not in {"invalid_grant", "unexpected_oauth_scope"}:
                        raise
                    if prune_invalid:
                        self.forget(account, external=True)
                    raise Problem("needs_auth") from None
                if row["refresh_token"] != previous:
                    row["revision"] = secrets.token_hex(16)
                self.save(row)
            return row["access_token"]

    def _pending(self, account):
        return self._path(account).with_name("pending_revoke")

    def retry_revoke(self, account):
        with self.guard(account):
            pending = self._pending(account)
            try:
                with pending.open("rb") as file:
                    row = decode(self.fernet.decrypt(file.read(32768)))
            except (OSError, InvalidToken, ValueError):
                return {"status": "google_settings_required"}
            if row["expires"] <= self.store.now():
                pending.unlink(missing_ok=True)
                return {"status": "google_settings_required"}
            try:
                self.google.oauth("revoke", {"token": row["refresh_token"]})
            except Problem:
                return {"status": "revocation_pending", "account_id": account}
            pending.unlink(missing_ok=True)
            return {"status": "google_revocation_requested"}

    def forget(self, account, *, revoke=False, external=False, delete_local=False):
        with self.guard(account):
            if revoke and not self._pending(account).exists():
                try:
                    row = self.load(account)
                except Problem:
                    row = None
                if row:
                    self._write_secret(self._pending(account),
                                       {"refresh_token": row["refresh_token"], "expires": self.store.now() + 7 * 86400})
            self.store.forget(account, external=external)
            self._path(account).unlink(missing_ok=True)
            if delete_local:
                self.forget_local(account)
            if revoke:
                return self.retry_revoke(account)
            self._pending(account).unlink(missing_ok=True)
            return {"status": "forgotten"}

    def pending_revocations(self):
        return [path.name for path in self.root.iterdir() if path.is_dir() and not path.is_symlink()
                and self._pending(path.name).is_file()]

    def sweep(self):
        for path in self.root.iterdir():
            if not path.is_dir() or path.is_symlink():
                continue
            account = path.name
            pending = self._pending(account)
            if pending.exists():
                self.store.forget(account)
                try:
                    with pending.open("rb") as file:
                        row = decode(self.fernet.decrypt(file.read(32768)))
                    if row["expires"] <= self.store.now():
                        pending.unlink(missing_ok=True)
                except (OSError, InvalidToken, ValueError, KeyError, TypeError):
                    pending.unlink(missing_ok=True)
            if self.store.forgotten(account):
                self._path(account).unlink(missing_ok=True)

    def maintain(self):
        self.sweep()
        for row in self.list():
            account = row["account_id"]
            with self.guard(account), suppress(Problem):
                record = self.load(account)
                last = record.get("last_verified", 0)
                if self.store.now() - last >= 29 * 86400:
                    try:
                        self.token(account, force=True)
                    except Problem:
                        self.forget(account, external=True)
                elif self.store.now() - last >= 86400:
                    self.token(account, force=True)
