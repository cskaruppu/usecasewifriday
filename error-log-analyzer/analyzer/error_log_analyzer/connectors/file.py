"""File connector: reads log files for upload/batch analysis and tails them for live polling.

Config (``type: file``)::

    path: logs/payments-api.log    # a file, a glob (logs/**/*.log) or a directory (*.log, *.txt, *.json, ...)
    format: auto                   # auto | json | logfmt | syslog | text | plain
    service: payments-api          # default service for lines that do not name one (else the file name)
    levels: [WARN, ERROR, FATAL]   # poll only these levels (optional)
    from_start: false              # first poll reads the whole file instead of the lookback window
    idle_flush_seconds: 2          # hold the last record this long, waiting for stack-trace lines
    encoding: utf-8                # any ASCII-compatible encoding (utf-8, latin-1, cp1252)

``fetch()`` reads whole files (``.gz`` too) and returns events in ``[start, end)``. ``poll()`` tails
each file by byte offset: only complete lines are read, a trailing partial line waits for its newline,
a shrunk / replaced file is read again from the start, and the last record is held back until the
next record starts or the file has been idle for ``idle_flush_seconds`` so stack traces stay attached.
Files are opened read-only, in binary mode, and closed after every read.
"""

from __future__ import annotations

import glob
import gzip
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from error_log_analyzer.connectors._common import SafeDescribeMixin, filter_events, iso_ms, normalize_levels, to_utc
from error_log_analyzer.connectors.base import LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery, utcnow
from error_log_analyzer.pipeline.parse import detect_format, parse_lines

EXTENSIONS = (".log", ".txt", ".json", ".jsonl", ".ndjson", ".gz")
TAIL_EXTENSIONS = (".log", ".txt", ".json", ".jsonl", ".ndjson")
_GLOB_CHARS = re.compile(r"[*?\[]")
_FINGERPRINT_LEN = 256
_ROTATION_SUFFIX = re.compile(r"([-_.]\d{4}-?\d{2}-?\d{2}.*|\.\d+)$")


def _service_from_name(path: Path) -> str:
    name = path.name
    for ext in (".gz",) + EXTENSIONS:
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
    name = _ROTATION_SUFFIX.sub("", name)
    return name or path.stem


@dataclass
class _TailState:
    offset: int = 0
    fingerprint: bytes = b""
    inode: int = 0
    align: bool = False                 # first read starts mid-file: skip to the next line start
    fmt: str | None = None
    sample: list[str] = field(default_factory=list)
    held_lines: list[str] = field(default_factory=list)
    held_since: datetime | None = None
    cutoff: datetime | None = None      # drop records older than this (first-poll lookback)


@register("file")
class FileSource(SafeDescribeMixin, LogSource):
    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        spec = config.get("path") or config.get("paths") or []
        self.paths: list[str] = [spec] if isinstance(spec, (str, Path)) else [str(p) for p in spec]
        self.paths = [str(p) for p in self.paths]
        self.fmt = str(config.get("format") or "auto")
        self.default_service: str | None = config.get("service") or None
        self.encoding = str(config.get("encoding") or "utf-8")
        self.recursive = bool(config.get("recursive", False))
        self.from_start = bool(config.get("from_start", False))
        self.idle_flush = float(config.get("idle_flush_seconds", 2.0))
        self.max_read_bytes = int(config.get("max_read_bytes", 16 * 1024 * 1024))
        self.initial_tail_bytes = int(config.get("initial_tail_bytes", 8 * 1024 * 1024))
        self._state: dict[str, _TailState] = {}
        self._backlog: deque[LogEvent] = deque()
        self.dropped_events = 0

    # -- files ----------------------------------------------------------------

    @staticmethod
    def _base(spec: str) -> Path:
        p = Path(spec).expanduser()
        if p.is_absolute():
            return p
        cwd = Path.cwd() / p
        if cwd.exists() or (_GLOB_CHARS.search(spec) and glob.glob(str(cwd), recursive=True)):
            return cwd
        from error_log_analyzer.config import PROJECT_ROOT
        alt = PROJECT_ROOT / p
        if alt.exists() or (_GLOB_CHARS.search(spec) and glob.glob(str(alt), recursive=True)):
            return alt
        return cwd

    def resolve_files(self, extensions: tuple[str, ...] = EXTENSIONS) -> list[Path]:
        found: dict[str, Path] = {}
        for spec in self.paths:
            base = self._base(spec)
            if _GLOB_CHARS.search(spec):
                candidates = [Path(p) for p in glob.glob(str(base), recursive=True)]
                candidates = [c for c in candidates if c.is_file()
                              and (c.suffix.lower() in extensions or extensions is EXTENSIONS)]
            elif base.is_dir():
                walker = base.rglob("*") if self.recursive else base.glob("*")
                candidates = [c for c in walker if c.is_file() and c.suffix.lower() in extensions]
            elif base.is_file():
                candidates = [base]
            else:
                candidates = []
            for c in candidates:
                if c.suffix.lower() == ".gz" and ".gz" not in extensions:
                    continue
                found.setdefault(str(c.resolve()), c)
        return [found[k] for k in sorted(found)]

    def _decode(self, data: bytes) -> str:
        enc = "utf-8-sig" if self.encoding.lower().replace("_", "-") in ("utf-8", "utf8") else self.encoding
        return data.decode(enc, errors="replace")

    def _read_file(self, path: Path) -> str:
        with open(path, "rb") as fh:
            data = fh.read()
        if path.suffix.lower() == ".gz" or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return self._decode(data)

    def _service_for(self, path: Path) -> str:
        return self.default_service or _service_from_name(path)

    # -- batch read -------------------------------------------------------------

    def render_query(self, query: LogQuery) -> str:
        parts = [f"levels={','.join(normalize_levels(query.levels)) or 'all'}",
                 f"services={','.join(query.services) or 'all'}"]
        if query.text:
            parts.append(f"text={query.text!r}")
        if query.text_any:
            parts.append(f"text in {query.text_any!r}")
        if query.trace_ids:
            parts.append(f"trace_ids={','.join(query.trace_ids)}")
        parts.append(f"max_rows={query.max_rows}")
        return (f"file read {', '.join(self.paths)} [{iso_ms(query.start)} .. {iso_ms(query.end)}) "
                f"({', '.join(parts)})")

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        events: list[LogEvent] = []
        for path in self.resolve_files():
            evs = parse_lines(self._read_file(path).splitlines(), self.fmt,
                              default_service=self._service_for(path), source_type="file")
            for ev in evs:
                ev.attributes.setdefault("file.name", path.name)
            events.extend(evs)
        events = filter_events(events, query)
        events.sort(key=lambda e: to_utc(e.timestamp))
        return events[: query.max_rows]

    # -- tail -----------------------------------------------------------------

    def render_tail(self) -> str:
        return (f"file tail {', '.join(self.paths)} (levels={','.join(self.poll_levels) or 'all'}, "
                f"services={','.join(self.services) or 'all'})")

    def poll(self, now: datetime | None = None, lookback: timedelta = timedelta(minutes=60),
             overlap: timedelta = timedelta(seconds=30)) -> list[LogEvent]:
        """New records since the previous poll (tailing by byte offset; ``overlap`` is not needed)."""
        now = now or utcnow()
        t0 = time.perf_counter()
        try:
            fresh = self._tail(now, lookback)
            self.last_error = None
        except Exception as exc:  # noqa: BLE001 - surface any failure in status
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.last_poll = utcnow()
        if self.poll_levels:
            wanted = set(normalize_levels(self.poll_levels))
            fresh = [e for e in fresh if e.level in wanted]
        if self.services:
            wanted_svc = {s.lower() for s in self.services}
            fresh = [e for e in fresh if e.service.lower() in wanted_svc]
        for ev in fresh:
            ev.source = self.name
            ev.source_type = self.type
            if ev.env is None and self.env:
                ev.env = self.env
        self._backlog.extend(fresh)
        limit = max(1, self.max_rows)
        while len(self._backlog) > limit * 10:
            self._backlog.popleft()
            self.dropped_events += 1
        out = [self._backlog.popleft() for _ in range(min(limit, len(self._backlog)))]
        self.events_read += len(out)
        self._cursor = now
        self.last_poll_ms = (time.perf_counter() - t0) * 1000
        return out

    def _tail(self, now: datetime, lookback: timedelta) -> list[LogEvent]:
        files = self.resolve_files(TAIL_EXTENSIONS)
        current = {str(f) for f in files}
        out: list[LogEvent] = []
        for key in [k for k in self._state if k not in current]:  # file removed: emit what it held
            state = self._state.pop(key)
            out.extend(self._parse(state, state.held_lines, Path(key)))
        for path in files:
            out.extend(self._tail_file(path, now, lookback))
        out.sort(key=lambda e: to_utc(e.timestamp))
        return out

    def _parse(self, state: _TailState, lines: list[str], path: Path) -> list[LogEvent]:
        if not lines:
            return []
        evs = parse_lines(lines, state.fmt or self.fmt, default_service=self._service_for(path), source_type="file")
        for ev in evs:
            ev.attributes.setdefault("file.name", path.name)
        if state.cutoff is not None:
            evs = [e for e in evs if to_utc(e.timestamp) >= state.cutoff]
        return evs

    def _tail_file(self, path: Path, now: datetime, lookback: timedelta) -> list[LogEvent]:
        key = str(path)
        try:
            st = path.stat()
        except OSError:
            return []
        out: list[LogEvent] = []
        state = self._state.get(key)
        if state is None:
            state = _TailState()
            if not self.from_start:
                state.cutoff = to_utc(now - lookback)
                state.offset = max(0, st.st_size - self.initial_tail_bytes)
                state.align = state.offset > 0
            self._state[key] = state
        try:
            with open(path, "rb") as fh:
                head = fh.read(_FINGERPRINT_LEN)
                inode = int(getattr(st, "st_ino", 0) or 0)
                rotated = (st.st_size < state.offset
                           or (state.inode and inode and inode != state.inode)
                           or (state.fingerprint and not head.startswith(state.fingerprint[: len(head)]))
                           or (state.fingerprint and len(head) < len(state.fingerprint)))
                if rotated:
                    out.extend(self._parse(state, state.held_lines, path))
                    state.held_lines, state.held_since = [], None
                    state.offset, state.fingerprint, state.align = 0, b"", False
                state.inode = inode
                fh.seek(state.offset)
                data = fh.read(self.max_read_bytes)
        except OSError:
            return out
        if state.align:
            nl = data.find(b"\n")
            if nl < 0:
                return out
            state.offset += nl + 1
            data = data[nl + 1:]
            state.align = False
        if state.offset == 0 or len(state.fingerprint) < _FINGERPRINT_LEN:
            state.fingerprint = head[:_FINGERPRINT_LEN]
        last_nl = data.rfind(b"\n")
        new_lines: list[str] = []
        if last_nl >= 0:
            complete = data[: last_nl + 1]
            state.offset += last_nl + 1
            new_lines = [ln.rstrip("\r") for ln in self._decode(complete).split("\n")[:-1]]
        if new_lines and state.fmt is None:
            if self.fmt != "auto":
                state.fmt = self.fmt
            else:
                state.sample.extend(ln for ln in new_lines if ln.strip())
                state.sample = state.sample[:200]
                if len(state.sample) >= 20 or (state.sample and detect_format(state.sample) != "plain"):
                    state.fmt = detect_format(state.sample)
                    state.sample = []
        if any(ln.strip() for ln in new_lines):
            evs = parse_lines(state.held_lines + new_lines, state.fmt or self.fmt,
                              default_service=self._service_for(path), source_type="file")
            if evs:
                last = evs[-1]
                emit = evs[:-1]
                idle = (time.time() - st.st_mtime) >= self.idle_flush and len(data) == last_nl + 1
                if idle:
                    emit.append(last)
                    state.held_lines, state.held_since = [], None
                else:
                    state.held_lines = (last.raw or last.message).split("\n")
                    state.held_since = now
                for ev in emit:
                    ev.attributes.setdefault("file.name", path.name)
                out.extend(e for e in emit if state.cutoff is None or to_utc(e.timestamp) >= state.cutoff)
        elif state.held_lines and state.held_since is not None \
                and (now - state.held_since).total_seconds() >= self.idle_flush:
            out.extend(self._parse(state, state.held_lines, path))
            state.held_lines, state.held_since = [], None
        return out

    # -- status ---------------------------------------------------------------

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            files = self.resolve_files()
        except OSError as exc:
            return ConnectionStatus(ok=False, detail=f"cannot list {', '.join(self.paths)}: {type(exc).__name__}")
        if not files:
            return ConnectionStatus(ok=False, detail=f"no log files match {', '.join(self.paths) or '(no path set)'}",
                                    latency_ms=(time.perf_counter() - t0) * 1000)
        unreadable = [f.name for f in files if not os.access(f, os.R_OK)]
        size = sum(f.stat().st_size for f in files)
        detail = f"{len(files)} file(s), {size / 1_048_576:.1f} MB"
        if unreadable:
            return ConnectionStatus(ok=False, detail=f"{detail}; not readable: {', '.join(unreadable[:5])}")
        return ConnectionStatus(ok=True, detail=detail, latency_ms=(time.perf_counter() - t0) * 1000)
