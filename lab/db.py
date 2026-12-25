"""SQLite state: jobs, leases, box health, events, wear samples, GitHub bookkeeping."""
import json
import os
import sqlite3
import threading
import time
from .config import CFG

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL, core TEXT, box TEXT, status TEXT NOT NULL,
  phase TEXT, params TEXT NOT NULL DEFAULT '{}', result TEXT,
  requester TEXT, pr INTEGER, sha TEXT, context TEXT,
  created REAL NOT NULL, started REAL, finished REAL, error TEXT);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS leases (
  box TEXT PRIMARY KEY, job_id INTEGER, holder TEXT NOT NULL, state TEXT NOT NULL, since REAL NOT NULL);
CREATE TABLE IF NOT EXISTS waiters (
  id INTEGER PRIMARY KEY AUTOINCREMENT, box TEXT NOT NULL, job_id INTEGER, holder TEXT, purpose TEXT, ttl REAL,
  since REAL NOT NULL, seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS boxes (
  name TEXT PRIMARY KEY, health TEXT NOT NULL DEFAULT 'ok', note TEXT, ip TEXT, last_seen REAL,
  legacy_owner TEXT, legacy_seen REAL, enrolled INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, job_id INTEGER, box TEXT, level TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS wear (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, box TEXT NOT NULL, job_id INTEGER,
  metric TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gh (
  key TEXT PRIMARY KEY, value TEXT, ts REAL);
"""

_local = threading.local()
_lock = threading.RLock()


def conn():
    c = getattr(_local, "c", None)
    if c is None:
        os.makedirs(CFG["state_dir"], exist_ok=True)
        c = sqlite3.connect(os.path.join(CFG["state_dir"], "lab.db"), timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        c.executescript(SCHEMA)
        for tab, col in (("boxes", "enrolled INTEGER DEFAULT 0"), ("boxes", "legacy_busy REAL"),
                         ("leases", "kind TEXT DEFAULT 'job'"), ("leases", "lease_id TEXT"),
                         ("leases", "purpose TEXT"), ("leases", "expires REAL"), ("leases", "ttl REAL")):
            try:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        _local.c = c
    return c


class tx:
    """BEGIN IMMEDIATE ... COMMIT: serialises writers across processes."""
    def __enter__(self):
        _lock.acquire()
        self.c = conn()
        self.c.execute("BEGIN IMMEDIATE")
        return self.c

    def __exit__(self, et, ev, tb):
        try:
            self.c.execute("ROLLBACK" if et else "COMMIT")
        finally:
            _lock.release()


def q(sql, *a):
    return [dict(r) for r in conn().execute(sql, a).fetchall()]


def one(sql, *a):
    r = conn().execute(sql, a).fetchone()
    return dict(r) if r else None


def event(msg, job_id=None, box=None, level="info"):
    conn().execute("INSERT INTO events(ts, job_id, box, level, msg) VALUES (?,?,?,?,?)",
                   (time.time(), job_id, box, level, msg))


def wear(box, metric, value, job_id=None):
    conn().execute("INSERT INTO wear(ts, box, job_id, metric, value) VALUES (?,?,?,?,?)",
                   (time.time(), box, job_id, metric, json.dumps(value)))


def gh_get(key):
    r = one("SELECT value FROM gh WHERE key=?", key)
    return json.loads(r["value"]) if r else None


def gh_set(key, value):
    conn().execute("INSERT OR REPLACE INTO gh(key, value, ts) VALUES (?,?,?)", (key, json.dumps(value), time.time()))
