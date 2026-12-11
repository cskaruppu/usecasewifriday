"""Base class for read-only log sources.

A connector turns one monitoring product into ``LogEvent`` objects. It may only
read: there is no method for writing, deleting or changing anything in the source.
Every request is capped by time window and row count before it leaves the analyzer.
"""

from __future__ import annotations

import hashlib
import logging
import time
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime, timedelta
from typing import Any, ClassVar

from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery, utcnow

log = logging.getLogger(__name__)

SECRET_HINTS = ("token", "password", "secret", "api_key", "apikey", "key", "credential", "authorization")


def redact(config: dict[str, Any]) -> dict[str, Any]:
    """Copy of a config dict with secret-looking values replaced."""
    out: dict[str, Any] = {}
    for k, v in config.items():
        if isinstance(v, dict):
            out[k] = redact(v)
        elif any(h in k.lower() for h in SECRET_HINTS) and v:
            out[k] = "********"
        else:
            out[k] = v
    return out


class ConnectorError(RuntimeError):
    """Raised when a source cannot be reached or answers with an error."""


class LogSource(ABC):
    """A read-only source of log events (Splunk, Elasticsearch, Loki, a file, ...)."""

    type: ClassVar[str] = "base"

    def __init__(self, name: str, config: dict[str, Any]):
        self.name = name
        self.config = config
        self.enabled: bool = bool(config.get("enabled", True))
        self.max_rows: int = int(config.get("max_rows", 5000))
        self.max_window = timedelta(hours=float(config.get("max_window_hours", 24)))
        self.poll_levels: list[str] = [lvl.upper() for lvl in config.get("levels", [])]
        self.services: list[str] = list(config.get("services", []))
        self.env: str | None = config.get("env")
        self.timeout: float = float(config.get("timeout_seconds", 30))
        self._cursor: datetime | None = None
        self._seen: deque[str] = deque(maxlen=20_000)
        self._seen_set: set[str] = set()
        self.last_error: str | None = None
        self.last_warning: str | None = None  # e.g. a poll that hit the row cap
        self.last_poll: datetime | None = None
        self.events_read: int = 0

    # -- to implement -------------------------------------------------------

    @abstractmethod
    def test_connection(self) -> ConnectionStatus:
        """Check reachability and credentials without reading log data."""

    @abstractmethod
    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        """Run one bounded, read-only query. ``query`` is already clamped."""

    def render_query(self, query: LogQuery) -> str:
        """Human-readable native query this source would run for ``query`` (never includes secrets)."""
        return f"{self.type} query {query.start.isoformat()} .. {query.end.isoformat()}"

    # -- shared behaviour ---------------------------------------------------

    def clamp(self, query: LogQuery) -> LogQuery:
        q = query.model_copy(deep=True)
        if q.end - q.start > self.max_window:
            q.start = q.end - self.max_window
        q.max_rows = max(1, min(q.max_rows, self.max_rows))
        if not q.services and self.services:
            q.services = list(self.services)
        if q.env is None and self.env:
            q.env = self.env
        return q

    def fetch(self, query: LogQuery) -> list[LogEvent]:
        q = self.clamp(query)
        events = self._fetch(q)[: q.max_rows]
        for ev in events:
            ev.source = self.name
            ev.source_type = self.type
            if ev.env is None and self.env:
                ev.env = self.env
        self.events_read += len(events)
        return events

    def poll(self, now: datetime | None = None, lookback: timedelta = timedelta(minutes=60),
             overlap: timedelta = timedelta(seconds=30)) -> list[LogEvent]:
        """Return events that arrived since the previous poll (de-duplicated across the overlap)."""
        now = now or utcnow()
        start = (self._cursor - overlap) if self._cursor else now - lookback
        query = LogQuery(start=start, end=now, levels=self.poll_levels, max_rows=self.max_rows)
        t0 = time.perf_counter()
        try:
            events = self.fetch(query)
            self.last_error = None
        except Exception as exc:  # noqa: BLE001 - surface any connector failure in status
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.last_poll = utcnow()
        fresh = []
        for ev in events:
            key = self._event_key(ev)
            if key in self._seen_set:
                continue
            if len(self._seen) == self._seen.maxlen:
                self._seen_set.discard(self._seen[0])
            self._seen.append(key)
            self._seen_set.add(key)
            fresh.append(ev)
        self._cursor = now
        self.last_poll_ms = (time.perf_counter() - t0) * 1000
        if len(events) >= query.max_rows:
            levels = "" if self.poll_levels else " Set levels: [WARN, ERROR, FATAL] on this source, or"
            self.last_warning = (f"The poll returned the {query.max_rows}-row cap, so older events in the window "
                                 f"were skipped.{levels} raise max_rows, or narrow the index or query.")
            log.warning("%s: %s", self.name, self.last_warning)
        else:
            self.last_warning = None
        return fresh

    @staticmethod
    def _event_key(ev: LogEvent) -> str:
        basis = f"{ev.timestamp.isoformat()}|{ev.service}|{ev.trace_id}|{ev.message[:300]}"
        return hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name, "type": self.type, "enabled": self.enabled,
            "config": redact(self.config), "last_error": self.last_error, "last_warning": self.last_warning,
            "last_poll": self.last_poll.isoformat() if self.last_poll else None,
            "events_read": self.events_read,
        }

    def close(self) -> None:  # pragma: no cover - optional
        pass
