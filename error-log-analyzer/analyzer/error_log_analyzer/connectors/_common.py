"""Helpers shared by the connectors: time conversion, level aliases, dot paths, templating,
record mapping, client-side filtering and secret scrubbing.

Nothing in here does I/O.
"""

from __future__ import annotations

import base64
import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

from error_log_analyzer.connectors.base import SECRET_HINTS
from error_log_analyzer.models import LEVELS, LogEvent, LogQuery
from error_log_analyzer.pipeline.parse import normalize_level, parse_line, parse_lines, parse_record, parse_timestamp

# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def to_utc(dt: datetime) -> datetime:
    """Aware UTC datetime (naive input is taken as UTC)."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def iso_ms(dt: datetime) -> str:
    """ISO 8601 in UTC with millisecond precision and a ``Z`` suffix."""
    dt = to_utc(dt)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def epoch_ms(dt: datetime) -> int:
    return int(to_utc(dt).timestamp() * 1000)


def epoch_ns(dt: datetime) -> int:
    dt = to_utc(dt)
    return int(dt.timestamp()) * 1_000_000_000 + dt.microsecond * 1000


def epoch_s(dt: datetime) -> str:
    """Epoch seconds as a decimal string (microsecond precision, no float rounding surprises)."""
    dt = to_utc(dt)
    return f"{int(dt.timestamp())}.{dt.microsecond:06d}"


def in_window(ev: LogEvent, query: LogQuery) -> bool:
    ts = to_utc(ev.timestamp)
    return to_utc(query.start) <= ts < to_utc(query.end)


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------

#: words that products commonly use for each canonical level
LEVEL_ALIASES: dict[str, list[str]] = {
    "TRACE": ["trace"],
    "DEBUG": ["debug"],
    "INFO": ["info", "information", "notice"],
    "WARN": ["warn", "warning"],
    "ERROR": ["error", "err", "severe"],
    "FATAL": ["fatal", "critical", "crit", "emerg", "alert", "panic"],
}


def normalize_levels(levels: Iterable[str]) -> list[str]:
    """Canonical level names (TRACE..FATAL), in severity order, without duplicates."""
    wanted = {normalize_level(lvl) for lvl in levels if str(lvl).strip()}
    return [lvl for lvl in LEVELS if lvl in wanted]


def level_words(levels: Iterable[str], *, include_short: bool = True) -> list[str]:
    """Lower-case words matching the given levels (``ERROR`` -> error, err, severe)."""
    out: list[str] = []
    for lvl in normalize_levels(levels):
        for word in LEVEL_ALIASES[lvl]:
            if not include_short and len(word) < 4:
                continue
            if word not in out:
                out.append(word)
    return out


# ---------------------------------------------------------------------------
# Dot paths
# ---------------------------------------------------------------------------


def get_path(obj: Any, path: str | None) -> Any:
    """Look up ``a.b.c`` in nested dicts/lists. Keys that contain dots (``"log.level"``) also match."""
    if path in (None, ""):
        return obj
    if isinstance(obj, dict) and path in obj:
        return obj[path]
    parts = str(path).split(".")
    cur = obj
    i = 0
    while i < len(parts):
        if isinstance(cur, dict):
            for j in range(len(parts), i, -1):
                key = ".".join(parts[i:j])
                if key in cur:
                    cur = cur[key]
                    i = j
                    break
            else:
                return None
        elif isinstance(cur, list):
            try:
                cur = cur[int(parts[i])]
            except (ValueError, IndexError):
                return None
            i += 1
        else:
            return None
    return cur


def set_path(obj: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def flatten(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, f"{key}."))
        else:
            out[key] = v
    return out


# ---------------------------------------------------------------------------
# Templating ({start_iso}, {max_rows}, ...)
# ---------------------------------------------------------------------------

PLACEHOLDERS = ("start_iso", "end_iso", "start_epoch", "end_epoch", "start_ms", "end_ms", "start_ns", "end_ns",
                "query", "max_rows", "services", "levels", "text")
_PLACEHOLDER_RE = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")


def template_context(query: LogQuery, query_string: str) -> dict[str, Any]:
    return {
        "start_iso": iso_ms(query.start), "end_iso": iso_ms(query.end),
        "start_epoch": int(to_utc(query.start).timestamp()), "end_epoch": int(to_utc(query.end).timestamp()),
        "start_ms": epoch_ms(query.start), "end_ms": epoch_ms(query.end),
        "start_ns": epoch_ns(query.start), "end_ns": epoch_ns(query.end),
        "query": query_string, "max_rows": int(query.max_rows),
        "services": ",".join(query.services), "levels": ",".join(normalize_levels(query.levels)),
        "text": query.text or "",
    }


def render_template(value: Any, ctx: dict[str, Any]) -> Any:
    """Recursively substitute known placeholders. A string that is exactly one placeholder keeps the
    value's type (so ``"{max_rows}"`` becomes an int in a JSON body). Unknown braces are left alone."""
    if isinstance(value, str):
        m = _PLACEHOLDER_RE.fullmatch(value)
        if m:
            return ctx[m.group(1)]
        return _PLACEHOLDER_RE.sub(lambda mm: str(ctx[mm.group(1)]), value)
    if isinstance(value, list):
        return [render_template(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: render_template(v, ctx) for k, v in value.items()}
    return value


def build_query_string(query: LogQuery, parts: dict[str, Any] | None, default: str = "") -> str:
    """Assemble the ``{query}`` placeholder for products without a dedicated connector.

    ``parts`` maps services / levels / text / trace_ids to a template using ``{values}`` (items joined
    with ``or``, default " OR ") or ``{value}`` (the text); ``level_values`` maps canonical levels to the
    product's words; ``join`` joins the parts. A native query always wins.
    """
    if query.native:
        return query.native
    parts = parts or {}
    if not parts:
        return default
    joiner = str(parts.get("or", " OR "))
    level_values = {str(k).upper(): v for k, v in (parts.get("level_values") or {}).items()}
    out: list[str] = [default] if default else []

    def add(key: str, values: list[str]) -> None:
        tpl = parts.get(key)
        if tpl and values:
            out.append(str(tpl).replace("{values}", joiner.join(values)).replace("{value}", values[0]))

    add("services", list(query.services))
    lv: list[str] = []
    for lvl in normalize_levels(query.levels):
        mapped = level_values.get(lvl, lvl.lower())
        lv.extend(mapped if isinstance(mapped, list) else [str(mapped)])
    add("levels", lv)
    add("text", [query.text] if query.text else [])
    add("trace_ids", list(query.trace_ids))
    return str(parts.get("join", " ")).join(x for x in out if x)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def parse_raw(raw: str, fmt: str = "auto", *, default_service: str | None = None, source_type: str = "",
              defaults: dict[str, Any] | None = None) -> LogEvent | None:
    """Parse one stored event that may span several lines (a record plus its stack trace)."""
    if raw is None or not str(raw).strip():
        return None
    raw = str(raw)
    lines = raw.splitlines()
    if len(lines) <= 1:
        return parse_line(raw, fmt, default_service=default_service, source_type=source_type, defaults=defaults)
    events = parse_lines(lines, fmt, default_service=default_service, source_type=source_type, defaults=defaults)
    if not events:
        return None
    ev = events[0]
    if len(events) > 1:  # several records stored as one event: keep them together
        consumed = len((ev.raw or "").splitlines())
        rest = "\n".join(lines[consumed:])
        ev.stack_trace = f"{ev.stack_trace}\n{rest}" if ev.stack_trace else rest
    ev.raw = raw
    return ev


_MAPPABLE = {"timestamp", "level", "service", "message", "trace_id", "span_id", "host", "env", "version",
             "logger", "stack_trace"}


def apply_overrides(ev: LogEvent, values: dict[str, Any]) -> LogEvent:
    """Set LogEvent fields from explicitly mapped values (None/empty values are ignored)."""
    for field, value in values.items():
        if value in (None, "", [], {}) or field not in _MAPPABLE:
            continue
        if field == "timestamp":
            ev.timestamp = parse_timestamp(value, ev.timestamp)
        elif field == "level":
            ev.level = normalize_level(value)
        elif field == "message":
            ev.message = value if isinstance(value, str) else json.dumps(value, default=str)
        elif field == "stack_trace" and isinstance(value, list):
            ev.stack_trace = "\n".join(map(str, value))
        else:
            setattr(ev, field, str(value))
    return ev


def map_item(item: Any, field_map: dict[str, str] | None = None, *, line_field: str | None = None,
             fmt: str = "auto", default_service: str | None = None, source_type: str = "") -> LogEvent | None:
    """Turn one result item (a dict from a REST/MCP response, or a raw string) into a ``LogEvent``.

    Without ``line_field`` the item is auto-detected with ``parse_record`` and ``field_map`` values win.
    With ``line_field`` the line is parsed; mapped values become defaults, except ``timestamp`` which
    always comes from the platform so the event stays inside the queried window.
    """
    field_map = field_map or {}
    if isinstance(item, str):
        return parse_raw(item, fmt, default_service=default_service, source_type=source_type)
    if not isinstance(item, dict):
        return None
    mapped = {f: get_path(item, p) for f, p in field_map.items()}
    raw_json = json.dumps(item, default=str)[:4000]
    if line_field:
        line = get_path(item, line_field)
        if line not in (None, ""):
            defaults = {k: v for k, v in mapped.items() if v not in (None, "") and k != "timestamp"}
            if "level" in defaults:
                defaults["level"] = normalize_level(defaults["level"])
            if mapped.get("timestamp") not in (None, ""):
                defaults["timestamp"] = parse_timestamp(mapped["timestamp"])
            ev = parse_raw(str(line), fmt, default_service=default_service, source_type=source_type,
                           defaults=defaults)
            if ev is not None:
                if mapped.get("timestamp") not in (None, ""):
                    ev.timestamp = parse_timestamp(mapped["timestamp"], ev.timestamp)
                skip = {line_field, *[p for p in field_map.values() if p]}
                ev.attributes.update({k: v for k, v in flatten(item).items() if k not in skip})
                return ev
    ev = parse_record(item, default_service=default_service, source_type=source_type, raw=raw_json)
    apply_overrides(ev, mapped)
    mapped_paths = {p for p in field_map.values() if p}
    ev.attributes = {k: v for k, v in ev.attributes.items() if k not in mapped_paths}
    return ev


def item_has_timestamp(item: Any, field_map: dict[str, str] | None) -> bool:
    if not isinstance(item, dict):
        return False
    if field_map and field_map.get("timestamp"):
        return get_path(item, field_map["timestamp"]) not in (None, "")
    flat = flatten(item)
    return any(k in flat for k in ("@timestamp", "timestamp", "ts", "time", "_time", "date", "datetime"))


# ---------------------------------------------------------------------------
# Client-side filtering (a safety net on top of the server-side query)
# ---------------------------------------------------------------------------


def filter_events(events: list[LogEvent], query: LogQuery, *, window: bool = True, levels: bool = True,
                  services: bool = True, text: bool = True, trace_ids: bool = True) -> list[LogEvent]:
    want_levels = set(normalize_levels(query.levels)) if (levels and query.levels) else None
    want_services = {s.lower() for s in query.services} if (services and query.services) else None
    needle = query.text.lower() if (text and query.text) else None
    any_of = [t.lower() for t in query.text_any if t] if text else []
    traces = [t for t in query.trace_ids if t] if trace_ids else []
    out = []
    for ev in events:
        if window and not in_window(ev, query):
            continue
        if want_levels is not None and ev.level not in want_levels:
            continue
        if want_services is not None and ev.service.lower() not in want_services:
            continue
        if needle is not None:
            hay = "\n".join(x for x in (ev.message, ev.stack_trace or "", ev.raw or "") if x).lower()
            if needle not in hay:
                continue
        if any_of:
            hay = "\n".join(x for x in (ev.message, ev.stack_trace or "", ev.raw or "") if x).lower()
            if not any(t in hay for t in any_of):
                continue
        if traces and ev.trace_id not in traces:
            blob = f"{ev.message}\n{ev.raw or ''}"
            if not any(t in blob for t in traces):
                continue
        out.append(ev)
    return out


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------

MASK = "********"
_FLAG_SECRET_RE = re.compile(r"^-{1,2}[\w-]*(token|password|passwd|secret|api[-_]?key|apikey|credential|auth)[\w-]*$",
                             re.I)
_FLAG_SECRET_EQ_RE = re.compile(r"^(-{1,2}[\w-]*(?:token|password|passwd|secret|api[-_]?key|apikey|credential|auth)"
                                r"[\w-]*=)(.+)$", re.I)
_URL_USERINFO_RE = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<user>[^/@\s:]*):(?P<pw>[^/@\s]*)@", re.I)


def _is_secret_key(key: str) -> bool:
    k = str(key).lower()
    return any(h in k for h in SECRET_HINTS)


def collect_secrets(config: Any) -> set[str]:
    """Every secret-looking value in a config tree (plus derived forms such as basic-auth base64)."""
    found: set[str] = set()

    def walk(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, str(k))
        elif isinstance(node, list):
            prev_flag = False
            for v in node:
                if isinstance(v, str) and key and _is_secret_key(key):
                    found.add(v)
                elif isinstance(v, str):
                    m = _FLAG_SECRET_EQ_RE.match(v)
                    if m:
                        found.add(m.group(2))
                    elif prev_flag and v:
                        found.add(v)
                    prev_flag = bool(_FLAG_SECRET_RE.match(v))
                else:
                    walk(v, key)
                    prev_flag = False
        elif isinstance(node, str):
            if key and _is_secret_key(key) and node:
                found.add(node)
                # "Bearer abc" / "ApiKey abc": also hide the bare token
                parts = node.split(None, 1)
                if len(parts) == 2:
                    found.add(parts[1])
            for m in _URL_USERINFO_RE.finditer(node):
                if m.group("pw"):
                    found.add(m.group("pw"))

    walk(config)
    if isinstance(config, dict):
        user, pw = config.get("username"), config.get("password")
        if user and pw:
            found.add(base64.b64encode(f"{user}:{pw}".encode()).decode())
        auth = config.get("auth")
        if isinstance(auth, dict) and auth.get("username") and auth.get("password"):
            found.add(base64.b64encode(f"{auth['username']}:{auth['password']}".encode()).decode())
    return {s for s in found if isinstance(s, str) and len(s) >= 4}


def scrub(text: Any, secrets: Iterable[str]) -> str:
    """Replace every known secret (and URL passwords) in ``text``."""
    s = str(text)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret and secret in s:
            s = s.replace(secret, MASK)
    return _URL_USERINFO_RE.sub(lambda m: f"{m.group('scheme')}{m.group('user')}:{MASK}@", s)


def safe_config(config: Any, secrets: set[str] | None = None) -> Any:
    """Deep copy of a config with secret values masked (keys, lists such as CLI args, URL passwords)."""
    secrets = collect_secrets(config) if secrets is None else secrets

    def walk(node: Any, key: str = "") -> Any:
        if isinstance(node, dict):
            return {k: (MASK if (_is_secret_key(str(k)) and v not in (None, "") and not isinstance(v, (dict, list)))
                        else walk(v, str(k))) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if isinstance(node, str):
            return scrub(node, secrets)
        return copy.deepcopy(node)

    return walk(config)


def display_url(url: str) -> str:
    """URL without user info, query string or fragment (for messages)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<invalid url>"


class SafeDescribeMixin:
    """Mixin for LogSource subclasses: ``describe()`` masks every secret, including CLI args and URLs."""

    config: dict[str, Any]

    def describe(self) -> dict[str, Any]:
        d = super().describe()  # type: ignore[misc]
        secrets = collect_secrets(self.config)
        d["config"] = safe_config(self.config, secrets)
        if d.get("last_error"):
            d["last_error"] = scrub(d["last_error"], secrets)
        return d
