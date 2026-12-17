"""Private persistent stores and project-wide transactionally reserved quota."""
import hashlib
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .core import Problem, canonical, decode, pacific_day

CACHE_TTL = 29 * 86400
PLAYLIST_ONCE = "playlist_once"
PLAYLIST_APPEND = "playlist_append"
OPERATION_ADMISSION = 86400
MAX_MANAGED_OPERATIONS = 10000
SCHEMA = """
CREATE TABLE IF NOT EXISTS cache(account TEXT, key TEXT, fetched REAL, value TEXT,
    PRIMARY KEY(account,key));
CREATE TABLE IF NOT EXISTS quota(day TEXT, bucket TEXT, used INTEGER,
    PRIMARY KEY(day,bucket));
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, account TEXT, data TEXT,
    digest TEXT, expires REAL, status TEXT, progress INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS plan_sources(plan TEXT PRIMARY KEY, account TEXT);
CREATE INDEX IF NOT EXISTS plans_account ON plans(account);
CREATE TABLE IF NOT EXISTS journal(plan TEXT, step INTEGER, state TEXT,
    PRIMARY KEY(plan,step));
CREATE TABLE IF NOT EXISTS profile_tombstones(account TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS tombstones(account TEXT PRIMARY KEY, revoked REAL, deadline REAL);
CREATE TABLE IF NOT EXISTS managed_operations(
    principal TEXT, channel TEXT, operation_key TEXT, input_digest TEXT NOT NULL,
    account TEXT NOT NULL, accepted REAL NOT NULL, plan TEXT UNIQUE, result TEXT, playlist_id TEXT,
    append_key TEXT, append_reserved INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(principal,channel,operation_key));
CREATE INDEX IF NOT EXISTS managed_operations_account ON managed_operations(account);
CREATE TABLE IF NOT EXISTS managed_clock(singleton INTEGER PRIMARY KEY CHECK(singleton=1), latest REAL NOT NULL);
"""


def append_scope(channel, account, playlist_id, video_id):
    digest = hashlib.sha256(canonical([account, playlist_id, video_id]).encode()).hexdigest()
    return PLAYLIST_APPEND, channel, digest


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("unsafe_directory")
    path.chmod(0o700)
    return path


class Store:
    def __init__(self, root, *, time_fn=time.time, search_budget=100, unit_budget=10000):
        self.root = private_directory(Path(root))
        self.path = self.root / "state.sqlite3"
        self.now = time_fn
        self.budgets = {"search": search_budget, "units": unit_budget}
        with self.transaction() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(managed_operations)")}
            if "append_key" not in columns:
                db.execute("ALTER TABLE managed_operations ADD COLUMN append_key TEXT")
            if "append_reserved" not in columns:
                db.execute("ALTER TABLE managed_operations ADD COLUMN append_reserved INTEGER NOT NULL DEFAULT 0")
            self._link_combined_append(db)
            # A process interrupted after recording an attempted write cannot safely repeat it.
            db.execute("UPDATE journal SET state='uncertain' WHERE state='sending'")
            db.execute("""UPDATE plans SET progress=(SELECT COUNT(*) FROM journal
                       WHERE plan=plans.id AND state IN ('applied','skipped')) WHERE status='executing'""")
            db.execute("""UPDATE plans SET status=CASE
                       WHEN EXISTS(SELECT 1 FROM journal WHERE plan=plans.id AND state='uncertain') THEN 'uncertain'
                       WHEN progress=json_array_length(json_extract(data,'$.steps')) THEN 'completed'
                       ELSE 'stopped' END WHERE status='executing'""")
            db.execute("""UPDATE plans SET status='stopped' WHERE status='approved'
                       AND id IN (SELECT plan FROM managed_operations)""")
            db.execute("""UPDATE managed_operations SET result=? WHERE result IS NULL AND plan IS NULL""",
                       (canonical({"status": "stopped", "reason": "operation_interrupted"}),))
            db.execute("""UPDATE managed_operations SET append_reserved=0 WHERE playlist_id IS NULL
                       AND append_reserved=1 AND (result IS NOT NULL OR plan IN
                       (SELECT id FROM plans WHERE status IN ('stopped','uncertain','completed')))""")
        self.path.chmod(0o600)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def charge(self, bucket, units):
        day = pacific_day(self.now())
        with self.transaction() as db:
            previous = db.execute("SELECT used FROM quota WHERE day=? AND bucket=?", (day, bucket)).fetchone()
            used = (previous[0] if previous else 0) + units
            if used > self.budgets[bucket]:
                raise Problem("local_quota_exhausted")
            db.execute("INSERT OR REPLACE INTO quota VALUES(?,?,?)", (day, bucket, used))
            db.execute("DELETE FROM quota WHERE day < date(?, '-32 days')", (day,))

    @staticmethod
    def _managed_clock(db, now):
        row = db.execute("SELECT latest FROM managed_clock WHERE singleton=1").fetchone()
        if not math.isfinite(now) or (row and now < row[0]):
            raise Problem("automation_clock_rollback")
        db.execute("INSERT OR REPLACE INTO managed_clock VALUES(1,?)", (now,))

    def claim_managed(self, scope, digest, account, issued, *, enabled, playlist_id=None):
        fixed_operation = scope[0] in {PLAYLIST_ONCE, PLAYLIST_APPEND}
        with self.transaction() as db:
            now = self.now()
            self._managed_clock(db, now)
            row = db.execute("""SELECT input_digest,account,accepted,plan,result,playlist_id
                              FROM managed_operations WHERE principal=? AND channel=? AND operation_key=?""",
                             scope).fetchone()
            if row:
                previous, owner, accepted, plan, result, recorded_id = row
                if not fixed_operation and now >= accepted + CACHE_TTL:
                    raise Problem("operation_key_expired")
                if previous != digest:
                    raise Problem("operation_key_conflict")
                if owner != account:
                    raise Problem("managed_target_changed")
                if playlist_id is not None and recorded_id is None:
                    db.execute("""UPDATE managed_operations SET playlist_id=? WHERE
                               principal=? AND channel=? AND operation_key=?""", (playlist_id, *scope))
                return plan, decode(result) if result is not None else None, recorded_id
            if scope[0] == PLAYLIST_APPEND:
                confirmed = self._combined_append_receipt(db, scope, account)
                if confirmed:
                    plan, result, recorded_id = confirmed
                    return plan, decode(result), recorded_id
            if not fixed_operation and not 0 <= now - issued < OPERATION_ADMISSION:
                raise Problem("operation_key_expired")
            if not enabled:
                raise Problem("writes_disabled")
            if scope[0] == PLAYLIST_APPEND:
                # Exchange the exact combined operation's reservation for this append row.
                db.execute("""UPDATE managed_operations SET append_reserved=0 WHERE principal=?
                           AND channel=? AND append_key=? AND account=? AND append_reserved=1""",
                           (PLAYLIST_ONCE, scope[1], scope[2], account))
            reserve = int(scope[0] == PLAYLIST_ONCE)
            occupied = db.execute("SELECT COUNT(*) + coalesce(SUM(append_reserved),0) FROM managed_operations")
            if occupied.fetchone()[0] + 1 + reserve > MAX_MANAGED_OPERATIONS:
                raise Problem("managed_operation_limit")
            db.execute("""INSERT INTO managed_operations
                       (principal,channel,operation_key,input_digest,account,accepted,playlist_id,append_reserved)
                       VALUES(?,?,?,?,?,?,?,?)""", (*scope, digest, account, now, playlist_id, reserve))
            return None

    @staticmethod
    def _link_combined_append(db, plan_id=None):
        # Older stores still have the video ID in the bound plan until it expires.
        rows = db.execute("""SELECT op.rowid,op.channel,op.account,op.playlist_id,
                                    json_extract(p.data,'$.steps[1].video_id')
                             FROM managed_operations AS op JOIN plans AS p ON p.id=op.plan AND p.account=op.account
                             WHERE op.principal=? AND op.playlist_id IS NOT NULL AND op.append_key IS NULL
                             AND op.plan=coalesce(?,op.plan)
                             AND json_extract(p.data,'$.channel_id')=op.channel
                             AND json_extract(p.data,'$.authority[2]')=op.operation_key
                             AND json_type(p.data,'$.steps[1].video_id')='text'""", (PLAYLIST_ONCE, plan_id)).fetchall()
        for row_id, channel, account, playlist_id, video_id in rows:
            kind, _, key = append_scope(channel, account, playlist_id, video_id)
            db.execute("""UPDATE managed_operations SET append_key=?, append_reserved=CASE WHEN EXISTS (
                       SELECT 1 FROM managed_operations WHERE principal=? AND channel=? AND operation_key=?
                       AND account=?) THEN 0 ELSE append_reserved END WHERE rowid=?""",
                       (key, kind, channel, key, account, row_id))

    def record_created_playlist(self, db, plan_id, playlist_id):
        db.execute("UPDATE managed_operations SET playlist_id=? WHERE plan=?", (playlist_id, plan_id))
        self._link_combined_append(db, plan_id)

    def playlist_once_record(self, scope):
        with self.transaction() as db:
            return db.execute("""SELECT playlist_id, result, plan, append_key FROM managed_operations
                                 WHERE principal=? AND channel=? AND operation_key=?""", scope).fetchone()

    @staticmethod
    def _combined_append_receipt(db, scope, account):
        return db.execute("""SELECT plan,result,playlist_id FROM managed_operations WHERE principal=?
                          AND channel=? AND append_key=? AND account=?
                          AND json_extract(result,'$.status') IN ('append_observed','verified')""",
                          (PLAYLIST_ONCE, scope[1], scope[2], account)).fetchone()

    def append_recorded(self, scope, account):
        with self.transaction() as db:
            row = db.execute("""SELECT 1 FROM managed_operations
                             WHERE principal=? AND channel=? AND operation_key=? AND account=?""",
                             (*scope, account)).fetchone()
            return bool(row or self._combined_append_receipt(db, scope, account))

    def record_playlist_once_evidence(self, scope, account, playlist_id, video_id, *, verified=False):
        append_key = append_scope(scope[1], account, playlist_id, video_id)[2]
        result = canonical({"status": "verified" if verified else "append_observed"})
        with self.transaction() as db:
            # The combined row also serves as the append receipt under its exact append key.
            updated = db.execute("""UPDATE managed_operations SET
                                 result=CASE WHEN json_extract(result,'$.status')='verified' THEN result ELSE ? END,
                                 append_key=?,append_reserved=0
                                 WHERE principal=? AND channel=? AND operation_key=? AND account=?
                                 AND playlist_id=? AND (append_key IS NULL OR append_key=?)""",
                                 (result, append_key, *scope, account, playlist_id, append_key))
            if updated.rowcount != 1:
                raise Problem("managed_operation_unavailable")

    def finish_managed(self, scope, result):
        with self.transaction() as db:
            db.execute("""UPDATE managed_operations SET result=?,
                       append_reserved=CASE WHEN playlist_id IS NULL THEN 0 ELSE append_reserved END
                       WHERE result IS NULL
                       AND principal=? AND channel=? AND operation_key=?""", (canonical(result), *scope))
            stored = db.execute("""SELECT result FROM managed_operations
                                WHERE principal=? AND channel=? AND operation_key=?""", scope).fetchone()
            return decode(stored[0])

    def quota(self):
        day = pacific_day(self.now())
        with self.transaction() as db:
            used = dict(db.execute("SELECT bucket,used FROM quota WHERE day=?", (day,)))
        return {"pacific_day": day, "buckets": {
            name: {"used": used.get(name, 0), "budget": budget}
            for name, budget in self.budgets.items()
        }, "external_usage": "unknown", "provenance": "local_project_estimate"}

    def cache_get(self, account, key, max_age):
        with self.transaction() as db:
            row = db.execute("SELECT fetched,value FROM cache WHERE account=? AND key=?", (account,key)).fetchone()
        if row and 0 <= self.now() - row[0] < min(CACHE_TTL, max_age):
            return {"fetched_at": row[0], "items": decode(row[1])}
        return None

    def invalidate_playlist_items(self, account, playlist_id):
        with self.transaction() as db:
            db.execute("""DELETE FROM cache WHERE account=? AND CASE WHEN json_valid(key)
                          THEN json_extract(key,'$[0]')='playlistItems'
                          AND json_extract(key,'$[1].playlistId')=? ELSE 0 END""", (account, playlist_id))

    def cache_put(self, account, key, value, fetched):
        serialized = canonical(value)
        if len(serialized) > 524288:
            return
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM tombstones WHERE account=?", (account,)).fetchone():
                db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?)", (account,key,fetched,serialized))
                db.execute("DELETE FROM cache WHERE rowid IN (SELECT rowid FROM cache ORDER BY fetched DESC LIMIT -1 OFFSET 256)")

    def forget(self, account, *, external=False):
        with self.transaction() as db:
            now = self.now()
            db.execute("INSERT OR IGNORE INTO tombstones VALUES(?,?,?)",
                       (account, now, now + (30 if external else 7) * 86400))
            db.execute("DELETE FROM cache WHERE account=?", (account,))
            db.execute("""UPDATE managed_operations SET plan=NULL,playlist_id=NULL,append_key=NULL,
                       append_reserved=0,result=? WHERE account=?""",
                       (canonical({"status": "stopped", "reason": "managed_grant_unavailable"}), account))
            affected = "SELECT id FROM plans WHERE account=? UNION SELECT plan FROM plan_sources WHERE account=?"
            for table, field in (("journal", "plan"), ("plans", "id")):
                db.execute(f"DELETE FROM {table} WHERE {field} IN ({affected})", (account, account))
            db.execute("DELETE FROM plan_sources WHERE plan NOT IN (SELECT id FROM plans)")

    def deleted_profiles(self):
        with self.transaction() as db:
            return [row[0] for row in db.execute("SELECT account FROM profile_tombstones")]

    def profile_deleted(self, account):
        with self.transaction() as db:
            return bool(db.execute("SELECT 1 FROM profile_tombstones WHERE account=?", (account,)).fetchone())

    def forget_profile_plans(self, account):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO profile_tombstones VALUES(?)", (account,))
            select = "SELECT plan FROM plan_sources WHERE account=? AND plan IN (SELECT id FROM plans WHERE json_extract(data, '$.profile_id')=?)"
            for table, field in (("journal", "plan"), ("plans", "id")):
                db.execute(f"DELETE FROM {table} WHERE {field} IN ({select})", (account,account))
            db.execute("DELETE FROM plan_sources WHERE plan NOT IN (SELECT id FROM plans)")

    def forgotten(self, account):
        with self.transaction() as db:
            return bool(db.execute("SELECT 1 FROM tombstones WHERE account=?", (account,)).fetchone())

    def purge(self):
        with self.transaction() as db:
            now = self.now()
            cutoff = now - CACHE_TTL
            db.execute("DELETE FROM cache WHERE fetched <= ?", (cutoff,))
            # Keep authoritative step states for interrupted combined operations
            # before dropping the plan and journal that contain them.
            db.execute("""UPDATE managed_operations SET result=(
                         SELECT json_object('status',
                             CASE WHEN p.status IN ('stopped','completed','uncertain')
                                  THEN p.status ELSE 'uncertain' END,
                             'operations', json_array(
                                 json_object('step', 0, 'status', CASE created.state WHEN 'sending' THEN 'uncertain'
                                             ELSE coalesce(created.state, 'not_run') END),
                                 json_object('step', 1, 'status', CASE appended.state WHEN 'sending' THEN 'uncertain'
                                             ELSE coalesce(appended.state, 'not_run') END)))
                         FROM plans AS p
                         LEFT JOIN journal AS created ON created.plan=p.id AND created.step=0
                         LEFT JOIN journal AS appended ON appended.plan=p.id AND appended.step=1
                         WHERE p.id=managed_operations.plan)
                         WHERE principal=? AND playlist_id IS NOT NULL AND result IS NULL
                         AND plan IN (SELECT id FROM plans WHERE expires <= ?)""", (PLAYLIST_ONCE, cutoff))
            db.execute("DELETE FROM journal WHERE plan IN (SELECT id FROM plans WHERE expires <= ?)",
                       (cutoff,))
            db.execute("DELETE FROM plan_sources WHERE plan IN (SELECT id FROM plans WHERE expires <= ?)",
                       (cutoff,))
            db.execute("""UPDATE managed_operations SET append_reserved=0 WHERE playlist_id IS NULL
                       AND append_reserved=1 AND plan IN (SELECT id FROM plans WHERE expires <= ?)""", (cutoff,))
            if db.execute("SELECT 1 FROM managed_clock WHERE singleton=1").fetchone():
                try:
                    self._managed_clock(db, now)
                except Problem:
                    pass
                else:
                    db.execute("""DELETE FROM managed_operations AS op WHERE principal <> ? AND accepted <= ?
                               AND NOT (principal = ? AND EXISTS (
                                   SELECT 1 FROM managed_operations AS combined
                                   WHERE combined.principal=? AND combined.account=op.account
                                   AND combined.channel=op.channel AND combined.append_key=op.operation_key)) AND
                               (result IS NOT NULL OR plan IN
                                (SELECT id FROM plans WHERE status IN ('completed','stopped','uncertain')))""",
                               (PLAYLIST_ONCE, cutoff, PLAYLIST_APPEND, PLAYLIST_ONCE))
            db.execute("DELETE FROM plans WHERE expires <= ?", (cutoff,))
