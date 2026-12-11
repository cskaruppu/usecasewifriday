"""Grafana Loki connector (read-only): LogQL through ``GET /loki/api/v1/query_range``.

Config (``type: loki``)::

    url: http://loki:3100
    username: ${LOKI_USER}            # optional basic auth (Grafana Cloud: instance id + API token)
    password: ${LOKI_PASSWORD}
    token: ${LOKI_TOKEN}              # or a bearer token
    tenant: team-a                    # optional X-Scope-OrgID for multi-tenant Loki
    service_label: service_name       # stream label that holds the service
    selector: '{namespace="prod"}'    # optional base stream selector
    page_size: 5000                   # entries per request (Loki's default max_entries_limit_per_query)

Only GET requests are made (``/ready``, ``/loki/api/v1/labels``, ``/loki/api/v1/status/buildinfo``,
``/loki/api/v1/query_range``).
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any

from error_log_analyzer.connectors._common import (
    SafeDescribeMixin, epoch_ns, filter_events, iso_ms, level_words, parse_raw, to_utc,
)
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery

_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RE2_SPECIAL = set(r"\.+*?()|[]{}^$")


def re2_escape(text: str) -> str:
    """Escape regex metacharacters for RE2 (Go). Unlike ``re.escape`` it leaves spaces and '-' alone."""
    return "".join("\\" + c if c in _RE2_SPECIAL else c for c in text)


def go_string(text: str) -> str:
    """A LogQL string literal. Backticks (raw strings) unless the text contains one."""
    if "`" not in text:
        return f"`{text}`"
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ns_to_dt(ns: Any) -> datetime:
    n = int(ns)
    return datetime.fromtimestamp(n // 1_000_000_000, tz=timezone.utc).replace(microsecond=(n % 1_000_000_000) // 1000)


@register("loki")
class LokiSource(SafeDescribeMixin, LogSource):
    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        headers, auth = auth_from_config(config)
        if config.get("tenant"):
            headers["X-Scope-OrgID"] = str(config["tenant"])
        self.http = HttpSession(config, product="Loki", base_url=str(config.get("url", "")), headers=headers,
                                auth=auth, auth_hint="check username/password or token (and tenant)")
        self.service_label = str(config.get("service_label") or "service_name")
        if not _LABEL_RE.match(self.service_label):
            raise ConnectorError(f"Loki: invalid service_label {self.service_label!r}")
        selector = str(config.get("selector") or "").strip()
        if selector and not (selector.startswith("{") and selector.endswith("}")):
            raise ConnectorError("Loki: selector must be a stream selector such as {namespace=\"prod\"}")
        self.base_matchers = selector[1:-1].strip().rstrip(",") if selector else ""
        self.page_size = max(1, int(config.get("page_size", 5000)))
        self.allow_native = bool(config.get("allow_native", True))
        self.fmt = str(config.get("format", "auto"))

    # -- query building ------------------------------------------------------

    def build_logql(self, query: LogQuery) -> str:
        if query.native:
            if not self.allow_native:
                raise ConnectorError("Loki: native LogQL is disabled for this source (allow_native: false)")
            return query.native.strip()
        matchers = [self.base_matchers] if self.base_matchers else []
        if query.services:
            if len(query.services) == 1:
                matchers.append(f"{self.service_label}={_quoted(query.services[0])}")
            else:
                matchers.append(f"{self.service_label}=~{_quoted('|'.join(re2_escape(s) for s in query.services))}")
        if not matchers:
            matchers.append(f'{self.service_label}=~".+"')
        logql = "{" + ", ".join(matchers) + "}"
        if query.levels:
            words = level_words(query.levels, include_short=False)
            logql += " |~ " + go_string(r"(?i)\b(" + "|".join(words) + r")\b")
        if query.text:
            logql += " |~ " + go_string("(?i)" + re2_escape(query.text))
        if query.text_any:
            logql += " |~ " + go_string("(?i)(" + "|".join(re2_escape(t) for t in query.text_any) + ")")
        if query.trace_ids:
            logql += " |~ " + go_string("|".join(re2_escape(t) for t in query.trace_ids))
        return logql

    def request_params(self, query: LogQuery, start: datetime | None = None,
                       limit: int | None = None) -> dict[str, str]:
        return {
            "query": self.build_logql(query),
            "start": str(epoch_ns(start or query.start)),
            "end": str(epoch_ns(query.end)),
            "limit": str(limit or min(int(query.max_rows), self.page_size)),
            "direction": "forward",
        }

    def render_query(self, query: LogQuery) -> str:
        p = self.request_params(query)
        return (f"{p['query']}\n-- time range: {iso_ms(query.start)} to {iso_ms(query.end)} "
                f"(start={p['start']}, end={p['end']}, limit={p['limit']}, direction=forward)")

    # -- fetching -------------------------------------------------------------

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        events: list[LogEvent] = []
        seen_at_boundary: set[tuple[int, str, str]] = set()
        start = query.start
        remaining = int(query.max_rows)
        for _ in range(1000):  # bounded paging
            limit = min(remaining + len(seen_at_boundary), self.page_size)
            params = self.request_params(query, start=start, limit=limit)
            data = self.http.get_json("/loki/api/v1/query_range", params=params)
            body = (data or {}).get("data") or {}
            if body.get("resultType") not in (None, "streams"):
                raise ConnectorError("Loki: native LogQL must be a log query (it returned "
                                     f"{body.get('resultType')}, not log lines)")
            entries: list[tuple[int, str, dict[str, str], dict[str, Any]]] = []
            for stream in body.get("result") or []:
                labels = stream.get("stream") or {}
                for value in stream.get("values") or []:
                    meta = value[2] if len(value) > 2 and isinstance(value[2], dict) else {}
                    entries.append((int(value[0]), str(value[1]), labels, meta))
            entries.sort(key=lambda e: e[0])
            new = 0
            last_ts = None
            for ts, line, labels, meta in entries:
                key = (ts, line, repr(sorted(labels.items())))
                if key in seen_at_boundary:
                    continue
                ev = self._to_event(ts, line, labels, meta)
                if ev is not None:
                    events.append(ev)
                    new += 1
                last_ts = ts
                if len(events) >= query.max_rows:
                    break
            if len(events) >= query.max_rows or len(entries) < limit or last_ts is None or new == 0:
                break
            remaining = int(query.max_rows) - len(events)
            # next page starts at the last timestamp; skip entries already returned at that instant
            seen_at_boundary = {(ts, line, repr(sorted(labels.items())))
                                for ts, line, labels, _m in entries if ts == last_ts}
            start = _ns_to_dt(last_ts)
        if query.levels and not query.native:
            events = filter_events(events, query, window=False, services=False, text=False, trace_ids=False)
        events = [e for e in events if to_utc(query.start) <= to_utc(e.timestamp) < to_utc(query.end)]
        return events[: query.max_rows]

    def _to_event(self, ts_ns: int, line: str, labels: dict[str, str], meta: dict[str, Any]) -> LogEvent | None:
        ts = _ns_to_dt(ts_ns)
        defaults: dict[str, Any] = {"timestamp": ts}
        svc = labels.get(self.service_label) or labels.get("service_name") or labels.get("app") \
            or labels.get("service") or labels.get("job") or labels.get("container")
        if svc and svc != "unknown_service":
            defaults["service"] = svc
        for key, names in (("env", ("env", "environment", "deployment_environment")),
                           ("host", ("host", "hostname", "instance", "node_name", "pod")),
                           ("trace_id", ("trace_id", "traceID", "traceId")),
                           ("level", ("level", "detected_level", "severity"))):
            for n in names:
                v = labels.get(n) or meta.get(n)
                if v:
                    defaults[key] = v.upper() if key == "level" else v
                    break
        ev = parse_raw(line, self.fmt, source_type="loki", defaults=defaults)
        if ev is None:
            return None
        ev.timestamp = ts  # Loki's entry time is what the window was applied to
        ev.attributes["loki.stream"] = dict(labels)
        if meta:
            ev.attributes["loki.metadata"] = dict(meta)
        return ev

    # -- status ---------------------------------------------------------------

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        notes = []
        try:
            resp = self.http.get("/ready", check=False)
            if resp.status_code == 200:
                notes.append("ready")
            elif resp.status_code not in (404, 401, 403):
                notes.append(f"/ready answered {resp.status_code}")
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        try:
            labels = self.http.get_json("/loki/api/v1/labels")
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        names = (labels or {}).get("data") or []
        version = None
        try:
            info = self.http.get_json("/loki/api/v1/status/buildinfo")
            version = (info or {}).get("version")
        except ConnectorError:
            pass
        has_label = self.service_label in names
        notes.append(f"{len(names)} labels" + ("" if has_label or not names else
                                                f"; label '{self.service_label}' not seen recently"))
        return ConnectionStatus(ok=True, version=version, latency_ms=(time.perf_counter() - t0) * 1000,
                                detail=f"Loki {version or '?'}; " + ", ".join(notes))

    def close(self) -> None:
        self.http.close()
