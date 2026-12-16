"""Private persistent stores and project-wide transactionally reserved quota."""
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
    PRIMARY KEY(principal,channel,operation_key));
CREATE INDEX IF NOT EXISTS managed_operations_account ON managed_operations(account);
CREATE TABLE IF NOT EXISTS managed_clock(singleton INTEGER PRIMARY KEY CHECK(singleton=1), latest REAL NOT NULL);
"""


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

    def claim_managed(self, scope, digest, account, issued, *, enabled):
        fixed_operation = scope[0] in {PLAYLIST_ONCE, PLAYLIST_APPEND}
        with self.transaction() as db:
            now = self.now()
            self._managed_clock(db, now)
            row = db.execute("""SELECT input_digest,account,accepted,plan,result,playlist_id
                              FROM managed_operations WHERE principal=? AND channel=? AND operation_key=?""",
                             scope).fetchone()
            if row:
                previous, owner, accepted, plan, result, playlist_id = row
                if not fixed_operation and now >= accepted + CACHE_TTL:
                    raise Problem("operation_key_expired")
                if previous != digest:
                    raise Problem("operation_key_conflict")
                if owner != account:
                    raise Problem("managed_target_changed")
                return plan, decode(result) if result is not None else None, playlist_id
            if not fixed_operation and not 0 <= now - issued < OPERATION_ADMISSION:
                raise Problem("operation_key_expired")
            if not enabled:
                raise Problem("writes_disabled")
            if db.execute("SELECT COUNT(*) FROM managed_operations").fetchone()[0] >= MAX_MANAGED_OPERATIONS:
                raise Problem("managed_operation_limit")
            db.execute("""INSERT INTO managed_operations(principal,channel,operation_key,input_digest,account,accepted)
                       VALUES(?,?,?,?,?,?)""", (*scope, digest, account, now))
            return None

    def playlist_once_record(self, scope):
        with self.transaction() as db:
            return db.execute("""SELECT playlist_id, result FROM managed_operations
                                 WHERE principal=? AND channel=? AND operation_key=?""", scope).fetchone()

    def finish_managed(self, scope, result):
        with self.transaction() as db:
            db.execute("""UPDATE managed_operations SET result=? WHERE result IS NULL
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
            db.execute("""UPDATE managed_operations SET plan=NULL,playlist_id=NULL,result=? WHERE account=?""",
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
            db.execute("DELETE FROM cache WHERE fetched <= ?", (self.now()-CACHE_TTL,))
            db.execute("DELETE FROM journal WHERE plan IN (SELECT id FROM plans WHERE expires <= ?)",
                       (self.now()-CACHE_TTL,))
            db.execute("DELETE FROM plan_sources WHERE plan IN (SELECT id FROM plans WHERE expires <= ?)",
                       (self.now()-CACHE_TTL,))
            now = self.now()
            if db.execute("SELECT 1 FROM managed_clock WHERE singleton=1").fetchone():
                try:
                    self._managed_clock(db, now)
                except Problem:
                    pass
                else:
                    db.execute("""DELETE FROM managed_operations WHERE principal <> 'playlist_once' AND accepted <= ? AND
                               (result IS NOT NULL OR plan IN
                                (SELECT id FROM plans WHERE status IN ('completed','stopped','uncertain')))""",
                               (now - CACHE_TTL,))
            db.execute("DELETE FROM plans WHERE expires <= ?", (self.now()-CACHE_TTL,))
