"""SQLite store for masked events, clusters, deployments, guides, feedback and audit.

One file, no server, so it runs the same on a Windows laptop and in a container.
Only masked text is ever written here.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Any, Iterable

from error_log_analyzer.models import LogEvent

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, level TEXT, level_rank INTEGER, service TEXT, env TEXT, version TEXT,
  trace_id TEXT, message TEXT, stack TEXT, logger TEXT, source TEXT, source_type TEXT,
  cluster_id TEXT, attrs TEXT, injection INTEGER DEFAULT 0, ingest_id TEXT, tenant TEXT, cloud TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_service_ts ON events(service, ts);
CREATE INDEX IF NOT EXISTS ix_events_trace ON events(trace_id);
CREATE INDEX IF NOT EXISTS ix_events_cluster ON events(cluster_id, ts);
CREATE INDEX IF NOT EXISTS ix_events_ingest ON events(ingest_id);

CREATE TABLE IF NOT EXISTS clusters (
  cluster_id TEXT PRIMARY KEY, service TEXT, template TEXT, level TEXT, level_rank INTEGER,
  count INTEGER DEFAULT 0, first_seen REAL, last_seen REAL, first_version TEXT, versions TEXT,
  envs TEXT, sources TEXT, category TEXT, category_prob REAL, category_source TEXT,
  severity TEXT, priority REAL DEFAULT 0, injection INTEGER DEFAULT 0, injection_detail TEXT,
  exception_type TEXT, updated REAL
);
CREATE TABLE IF NOT EXISTS cluster_minutes (
  cluster_id TEXT, minute INTEGER, count INTEGER, PRIMARY KEY (cluster_id, minute)
);
CREATE TABLE IF NOT EXISTS template_ids (
  service TEXT, drain_id INTEGER, cluster_id TEXT, PRIMARY KEY (service, drain_id)
);
CREATE TABLE IF NOT EXISTS deployments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, service TEXT, env TEXT, version TEXT, previous_version TEXT,
  ts REAL, source TEXT, change_id TEXT, UNIQUE(service, env, version, ts)
);
CREATE TABLE IF NOT EXISTS guides (
  cache_key TEXT PRIMARY KEY, cluster_id TEXT, json TEXT, score REAL, band TEXT,
  created REAL, generated_by TEXT, tokens INTEGER
);
CREATE INDEX IF NOT EXISTS ix_guides_cluster ON guides(cluster_id, created);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, cluster_id TEXT, guide_key TEXT, user TEXT, action TEXT,
  category TEXT, note TEXT, score REAL, band TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS labels (
  id INTEGER PRIMARY KEY AUTOINCREMENT, template TEXT, category TEXT, service TEXT, user TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS kb_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, cluster_id TEXT, title TEXT, body TEXT, status TEXT,
  user TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS uploads (
  hash TEXT PRIMARY KEY, ts REAL, filename TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, user TEXT, role TEXT, action TEXT, detail TEXT,
  result_size INTEGER
);
CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, purpose TEXT, model TEXT, prompt_tokens INTEGER,
  completion_tokens INTEGER, cluster_id TEXT, ok INTEGER
);
CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY, value REAL);
"""

# Columns added after the first release: (table, column, type). Added in place on older databases.
MIGRATIONS = [
    ("events", "tenant", "TEXT"), ("events", "cloud", "TEXT"),
    ("feedback", "manual_minutes", "REAL"),
    ("kb_drafts", "category", "TEXT"), ("kb_drafts", "apps", "TEXT"), ("kb_drafts", "kb_id", "TEXT"),
    ("kb_drafts", "reviewer", "TEXT"), ("kb_drafts", "reviewed", "REAL"), ("kb_drafts", "review_note", "TEXT"),
]


def to_epoch(dt: datetime) -> float:
    return dt.timestamp()


def from_epoch(ts: float | None) -> datetime | None:
    return None if ts is None else datetime.fromtimestamp(ts, tz=timezone.utc)


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            for table, column, kind in MIGRATIONS:
                cols = {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}
                if column not in cols:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            self._db.execute("CREATE INDEX IF NOT EXISTS ix_events_tenant_ts ON events(tenant, ts)")
            self._db.commit()

    # -- low level ----------------------------------------------------------

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, tuple(params))
            self._db.commit()
            return cur

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        with self._lock:
            self._db.executemany(sql, [tuple(r) for r in rows])
            self._db.commit()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute(sql, tuple(params)).fetchone()
        return default if row is None or row[0] is None else row[0]

    # -- events -------------------------------------------------------------

    def insert_events(self, events: list[tuple[LogEvent, str | None, bool]], ingest_id: str,
                      dims: Callable[[LogEvent], tuple[str, str]] | None = None) -> None:
        """``dims`` gives (tenant, cloud) for an event; without it they come from its attributes."""
        rows = []
        for ev, cluster_id, injection in events:
            tenant, cloud = dims(ev) if dims else (str(ev.attributes.get("client") or ""),
                                                   str(ev.attributes.get("cloud") or ""))
            rows.append((
                to_epoch(ev.timestamp), ev.level, ev.level_rank, ev.service, ev.env, ev.version, ev.trace_id,
                ev.message[:4000], (ev.stack_trace or "")[:8000] or None, ev.logger, ev.source, ev.source_type,
                cluster_id, json.dumps(ev.attributes, default=str)[:4000] if ev.attributes else None,
                1 if injection else 0, ingest_id, tenant or None, cloud or None,
            ))
        self.executemany(
            "INSERT INTO events(ts, level, level_rank, service, env, version, trace_id, message, stack, logger,"
            " source, source_type, cluster_id, attrs, injection, ingest_id, tenant, cloud)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows)

    def prune(self, older_than: float, max_rows: int) -> int:
        removed = self.execute("DELETE FROM events WHERE ts < ?", (older_than,)).rowcount
        total = self.scalar("SELECT COUNT(*) FROM events", default=0)
        if total > max_rows:
            cutoff = self.scalar("SELECT ts FROM events ORDER BY ts DESC LIMIT 1 OFFSET ?", (max_rows,))
            if cutoff is not None:
                removed += self.execute("DELETE FROM events WHERE ts <= ?", (cutoff,)).rowcount
        self.execute("DELETE FROM cluster_minutes WHERE minute < ?", (int(older_than // 60),))
        return removed

    # -- counters -----------------------------------------------------------

    def incr(self, key: str, by: float = 1) -> None:
        self.execute("INSERT INTO counters(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = value + ?",
                     (key, by, by))

    def counters(self) -> dict[str, float]:
        return {r["key"]: r["value"] for r in self.query("SELECT key, value FROM counters")}

    # -- audit --------------------------------------------------------------

    def audit(self, user: str, role: str, action: str, detail: dict[str, Any] | None = None,
              result_size: int | None = None) -> None:
        self.execute("INSERT INTO audit(ts, user, role, action, detail, result_size) VALUES (?,?,?,?,?,?)",
                     (time.time(), user, role, action, json.dumps(detail or {}, default=str)[:4000], result_size))

    def reset(self) -> None:
        with self._lock:
            for table in ("events", "clusters", "cluster_minutes", "template_ids", "deployments", "guides",
                          "feedback", "labels", "kb_drafts", "llm_usage", "counters", "uploads"):
                self._db.execute(f"DELETE FROM {table}")
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()
