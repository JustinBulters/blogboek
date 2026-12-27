"""SQLite access. One connection per thread, one writer at a time.

Rollback journal instead of WAL on purpose: Debian's SQLite may lack the fix for the
WAL-reset bug (https://www.sqlite.org/wal.html), and eight judges do not need WAL.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .settings import settings

_local = threading.local()
_write_lock = threading.RLock()
_generation = 0

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('superadmin','admin','judge')),
  active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL, flash TEXT);
CREATE TABLE IF NOT EXISTS login_failures(key TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_failures ON login_failures(key, ts);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scoring_versions(
  id INTEGER PRIMARY KEY, model_yaml TEXT NOT NULL, prompt TEXT NOT NULL,
  created_at TEXT NOT NULL, created_by TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS pairs(
  id INTEGER PRIMARY KEY, number INTEGER NOT NULL UNIQUE, category TEXT NOT NULL, url TEXT NOT NULL DEFAULT '',
  check_status TEXT NOT NULL DEFAULT '', check_message TEXT NOT NULL DEFAULT '', checked_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots(
  id INTEGER PRIMARY KEY, pair_id INTEGER NOT NULL REFERENCES pairs(id) ON DELETE CASCADE,
  day INTEGER NOT NULL CHECK(day IN (1,2)), source TEXT NOT NULL CHECK(source IN ('web','pdf')),
  taken_at TEXT NOT NULL, taken_by TEXT NOT NULL, url TEXT NOT NULL, platform TEXT NOT NULL,
  file TEXT, sha256 TEXT NOT NULL, base_snapshot_id INTEGER, warnings TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS snapshot_posts(
  id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL, ext_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, link TEXT NOT NULL DEFAULT '',
  published TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL DEFAULT '', html TEXT NOT NULL, text TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('new','changed','same')), score_text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_posts ON snapshot_posts(snapshot_id, ord);
CREATE TRIGGER IF NOT EXISTS snapshots_fixed BEFORE UPDATE ON snapshots
  BEGIN SELECT RAISE(ABORT, 'snapshots are immutable'); END;
CREATE TRIGGER IF NOT EXISTS snapshot_posts_fixed BEFORE UPDATE ON snapshot_posts
  BEGIN SELECT RAISE(ABORT, 'snapshots are immutable'); END;
CREATE TABLE IF NOT EXISTS pair_days(
  pair_id INTEGER NOT NULL REFERENCES pairs(id) ON DELETE CASCADE, day INTEGER NOT NULL CHECK(day IN (1,2)),
  snapshot_id INTEGER REFERENCES snapshots(id), read_status TEXT NOT NULL DEFAULT '', read_message TEXT NOT NULL DEFAULT '',
  claimed_by INTEGER REFERENCES users(id), claimed_at TEXT, confirmed_by TEXT, confirmed_at TEXT,
  remark TEXT NOT NULL DEFAULT '', PRIMARY KEY(pair_id, day));
CREATE TABLE IF NOT EXISTS ai_runs(
  id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
  version_id INTEGER NOT NULL REFERENCES scoring_versions(id), fingerprint TEXT NOT NULL, model TEXT NOT NULL,
  run_no INTEGER NOT NULL, force_no INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed')), result TEXT, flags TEXT NOT NULL DEFAULT '[]',
  total REAL, error TEXT NOT NULL DEFAULT '', tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
  UNIQUE(snapshot_id, fingerprint, model, run_no, force_no));
CREATE TABLE IF NOT EXISTS scores(
  pair_id INTEGER NOT NULL REFERENCES pairs(id) ON DELETE CASCADE, day INTEGER NOT NULL, key TEXT NOT NULL,
  value REAL NOT NULL, checks TEXT NOT NULL DEFAULT '{}', reason TEXT NOT NULL DEFAULT '', ai_low REAL, ai_high REAL,
  version_id INTEGER NOT NULL, fingerprint TEXT NOT NULL, snapshot_id INTEGER, updated_by TEXT NOT NULL,
  updated_at TEXT NOT NULL, PRIMARY KEY(pair_id, day, key));
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, username TEXT NOT NULL, action TEXT NOT NULL, pair INTEGER, day INTEGER,
  field TEXT NOT NULL DEFAULT '', old TEXT NOT NULL DEFAULT '', new TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('check','snapshot','ai')), dedupe TEXT NOT NULL,
  payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','done','failed')),
  attempts INTEGER NOT NULL DEFAULT 0, run_after REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active ON jobs(dedupe) WHERE status IN ('queued','running');
CREATE INDEX IF NOT EXISTS ix_jobs ON jobs(status, kind, run_after);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path=None) -> sqlite3.Connection:
    con = sqlite3.connect(path or settings.db_path, timeout=20, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA secure_delete=ON")
    return con


def con() -> sqlite3.Connection:
    if getattr(_local, "con", None) is None or _local.generation != _generation:
        _local.con = connect()
        _local.generation = _generation
    return _local.con


def reset_connections():
    """Force every thread to reconnect (used by tests that swap the database)."""
    global _generation
    _generation += 1


def rows(sql, *args):
    return con().execute(sql, args).fetchall()


def row(sql, *args):
    return con().execute(sql, args).fetchone()


def value(sql, *args, default=None):
    result = row(sql, *args)
    return default if result is None or result[0] is None else result[0]


@contextmanager
def tx():
    """Serialised write transaction; nested use joins the outer transaction."""
    with _write_lock:
        c = con()
        if c.in_transaction:
            yield c
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise


def init():
    settings.make_dirs()
    con().executescript(SCHEMA)


def get_setting(key, default=""):
    return value("SELECT value FROM settings WHERE key=?", key, default=default)


def set_setting(key, val):
    with tx() as c:
        c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(val)))


def audit(username, action, pair=None, day=None, field="", old="", new="", reason=""):
    with tx() as c:
        c.execute("INSERT INTO audit(ts,username,action,pair,day,field,old,new,reason) VALUES(?,?,?,?,?,?,?,?,?)",
                  (now(), username, action, pair, day, field, str(old), str(new), reason))


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
