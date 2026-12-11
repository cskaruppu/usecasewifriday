"""Format detection, multiline joining and normalisation into ``LogEvent``.

Supported formats: JSON lines (including Elastic Common Schema and Logback JSON),
logfmt, syslog (RFC 3164 and 5424), and plain text with a leading timestamp
(Python logging, log4j/Logback patterns). Continuation lines such as Java and
Python stack traces are joined to the record they belong to.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable

from error_log_analyzer.models import LogEvent, utcnow

# ---------------------------------------------------------------------------
# Field aliases (first match wins). Dotted names also match nested dicts.
# ---------------------------------------------------------------------------

TS_KEYS = ["@timestamp", "timestamp", "ts", "time", "_time", "date", "datetime", "eventTime", "asctime"]
LEVEL_KEYS = ["level", "log.level", "severity", "levelname", "lvl", "loglevel", "severity_text", "status"]
MSG_KEYS = ["message", "msg", "log", "event.original", "body", "text", "_raw"]
SERVICE_KEYS = ["service", "service.name", "app", "application", "app_name", "serviceName",
                "kubernetes.labels.app", "container.name", "source_service"]
TRACE_KEYS = ["trace_id", "traceId", "trace.id", "traceid", "dd.trace_id", "otelTraceID", "trace"]
SPAN_KEYS = ["span_id", "spanId", "span.id", "spanid", "dd.span_id", "otelSpanID"]
HOST_KEYS = ["host", "host.name", "hostname", "host.hostname"]
ENV_KEYS = ["env", "environment", "deployment.environment", "service.environment"]
VERSION_KEYS = ["version", "service.version", "app_version", "release"]
LOGGER_KEYS = ["logger", "logger_name", "log.logger", "loggerName", "name"]
STACK_KEYS = ["stack_trace", "stacktrace", "error.stack_trace", "exception", "exc_info", "stack", "err.stack"]

KNOWN_KEYS = set(TS_KEYS + LEVEL_KEYS + MSG_KEYS + SERVICE_KEYS + TRACE_KEYS + SPAN_KEYS + HOST_KEYS
                 + ENV_KEYS + VERSION_KEYS + LOGGER_KEYS + STACK_KEYS)

_LEVEL_MAP = {
    "trace": "TRACE", "finest": "TRACE", "finer": "TRACE",
    "debug": "DEBUG", "fine": "DEBUG", "d": "DEBUG", "dbg": "DEBUG",
    "info": "INFO", "information": "INFO", "informational": "INFO", "notice": "INFO", "i": "INFO", "config": "INFO",
    "warn": "WARN", "warning": "WARN", "w": "WARN",
    "error": "ERROR", "err": "ERROR", "e": "ERROR", "severe": "ERROR",
    "fatal": "FATAL", "critical": "FATAL", "crit": "FATAL", "emerg": "FATAL", "emergency": "FATAL",
    "alert": "FATAL", "panic": "FATAL", "f": "FATAL",
}
# syslog severities 0..7
_SYSLOG_SEVERITY = {0: "FATAL", 1: "FATAL", 2: "FATAL", 3: "ERROR", 4: "WARN", 5: "INFO", 6: "INFO", 7: "DEBUG"}


def normalize_level(value: Any) -> str:
    if value is None:
        return "INFO"
    if isinstance(value, (int, float)):
        # Numeric levels in JSON logs mostly come from pino / bunyan (Node.js): 60 fatal .. 10 trace.
        # 0..7 are syslog severities.
        n = int(value)
        if n <= 7:
            return _SYSLOG_SEVERITY.get(n, "INFO")
        for floor, name in ((60, "FATAL"), (50, "ERROR"), (40, "WARN"), (30, "INFO"), (20, "DEBUG")):
            if n >= floor:
                return name
        return "TRACE"
    text = str(value).strip().lower()
    if text.isdigit():
        return normalize_level(int(text))
    return _LEVEL_MAP.get(text, "INFO" if not text else _LEVEL_MAP.get(text[:4], "INFO"))


# ---------------------------------------------------------------------------
# Timestamps
# ---------------------------------------------------------------------------

_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d{1,9}))?\s*(Z|[+-]\d{2}:?\d{2})?$"
)
_SYSLOG_TS_RE = re.compile(r"^([A-Z][a-z]{2})\s+(\d{1,2})\s(\d{2}:\d{2}:\d{2})$")
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def parse_timestamp(value: Any, default: datetime | None = None) -> datetime:
    """Parse ISO 8601, 'YYYY-MM-DD HH:MM:SS,mmm', epoch seconds/ms/ns, or syslog time. Returns UTC."""
    if value is None or value == "":
        return default or utcnow()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,19}(\.\d+)?", value)):
        num = float(value)
        if num > 1e17:
            num /= 1e9
        elif num > 1e14:
            num /= 1e6
        elif num > 1e11:
            num /= 1e3
        return datetime.fromtimestamp(num, tz=timezone.utc)
    text = str(value).strip()
    m = _ISO_RE.match(text)
    if m:
        date, clock, frac, tz = m.groups()
        frac = (frac or "0")[:6].ljust(6, "0")
        dt = datetime.fromisoformat(f"{date}T{clock}.{frac}")
        if tz and tz != "Z":
            tz = tz if ":" in tz else f"{tz[:3]}:{tz[3:]}"
            dt = datetime.fromisoformat(f"{date}T{clock}.{frac}{tz}")
            return dt.astimezone(timezone.utc)
        return dt.replace(tzinfo=timezone.utc)
    m = _SYSLOG_TS_RE.match(text)
    if m:
        mon, day, clock = m.groups()
        now = default or utcnow()
        dt = datetime.fromisoformat(f"{now.year}-{_MONTHS.get(mon, 1):02d}-{int(day):02d}T{clock}")
        return dt.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return default or utcnow()


# ---------------------------------------------------------------------------
# Record-level parsers
# ---------------------------------------------------------------------------


def _flatten(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, f"{key}."))
        else:
            out[key] = v
    return out


def _first(flat: dict[str, Any], keys: list[str]) -> Any:
    for k in keys:
        v = flat.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


# Python also has lowercase exception classes behind a module prefix: socket.gaierror, socket.timeout, struct.error
_LOWER_EXC = r"(?:[a-z_]\w*\.)+[a-z_]*(?:error|timeout)(?=:)"
_EXC_RE = re.compile(r"^(?:Caused by:\s*)?((?:[a-zA-Z_][\w$]*\.)*[A-Z][\w$]*(?:Error|Exception|Exit|Interrupt|Failure|Fault)\b|"
                     + _LOWER_EXC + ")")


def exception_type(stack: str | None, message: str = "") -> str | None:
    """Return the most specific exception class named in a stack trace or message."""
    candidates: list[str] = []
    for line in (stack or "").splitlines():
        m = _EXC_RE.match(line.strip())
        if m:
            candidates.append(m.group(1))
    if candidates:
        # Python tracebacks put the exception last; Java puts it first, then "Caused by" (root cause) last.
        return candidates[-1]
    m = _EXC_RE.search(message)
    return m.group(1) if m else None


def parse_record(record: dict[str, Any], *, default_service: str | None = None, source: str = "",
                 source_type: str = "", raw: str | None = None, defaults: dict[str, Any] | None = None) -> LogEvent:
    """Turn a dict (a JSON log line, an ECS document, a Splunk result) into a ``LogEvent``."""
    flat = _flatten(record)
    defaults = defaults or {}
    message = _first(flat, MSG_KEYS)
    if isinstance(message, (dict, list)):
        message = json.dumps(message)
    stack = _first(flat, STACK_KEYS)
    if isinstance(stack, list):
        stack = "\n".join(map(str, stack))
    level = _first(flat, LEVEL_KEYS[:-1])
    keep = set()
    if level is None and not str(flat.get("status", "")).strip().isdigit():
        level = _first(flat, ["status"])  # Datadog-style level field
    elif "status" in flat:
        keep.add("status")  # an HTTP status code, not a level
    service = _first(flat, SERVICE_KEYS) or defaults.get("service") or default_service or "unknown"
    attrs = {k: v for k, v in flat.items() if (k not in KNOWN_KEYS or k in keep) and not k.startswith("_")}
    msg = str(message) if message is not None else (raw or json.dumps(record))[:2000]
    # A message whose first line is the record and the rest a stack trace (common in JSON appenders).
    if stack is None and "\n" in msg:
        first, rest = msg.split("\n", 1)
        if re.search(r"^\s+at |Traceback|^\s+File ", rest, re.M):
            msg, stack = first, rest
    event = LogEvent(
        timestamp=parse_timestamp(_first(flat, TS_KEYS), defaults.get("timestamp")),
        level=normalize_level(level) if level is not None else defaults.get("level", "INFO"),
        service=str(service),
        message=msg,
        trace_id=_str(_first(flat, TRACE_KEYS)) or defaults.get("trace_id"),
        span_id=_str(_first(flat, SPAN_KEYS)),
        host=_str(_first(flat, HOST_KEYS)) or defaults.get("host"),
        env=_str(_first(flat, ENV_KEYS)) or defaults.get("env"),
        version=_str(_first(flat, VERSION_KEYS)) or defaults.get("version"),
        logger=_str(_first(flat, LOGGER_KEYS)),
        stack_trace=str(stack) if stack else None,
        attributes=attrs,
        source=source,
        source_type=source_type,
        raw=raw if raw is not None else json.dumps(record, default=str)[:4000],
    )
    _enrich_exception(event)
    return event


def _str(v: Any) -> str | None:
    return None if v is None else str(v)


def _enrich_exception(event: LogEvent) -> None:
    exc = exception_type(event.stack_trace, event.message)
    if exc:
        event.attributes.setdefault("exception_type", exc)


_LOGFMT_RE = re.compile(r'([\w.@-]+)=("(?:[^"\\]|\\.)*"|\S*)')


def parse_logfmt(line: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in _LOGFMT_RE.findall(line):
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = bytes(value[1:-1], "utf-8").decode("unicode_escape", errors="replace")
        out[key] = value
    return out


_SYSLOG5424_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>1 (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<proc>\S+) (?P<msgid>\S+) "
    r"(?P<sd>-|\[.*?\])\s?(?P<msg>.*)$")
_SYSLOG3164_RE = re.compile(
    r"^(?:<(?P<pri>\d{1,3})>)?(?P<ts>[A-Z][a-z]{2}\s+\d{1,2}\s\d{2}:\d{2}:\d{2}) (?P<host>\S+) "
    r"(?P<app>[\w./-]+)(?:\[(?P<pid>\d+)\])?: (?P<msg>.*)$")

_TS_PREFIX = r"(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?)"
_LEVEL_WORD = r"(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|SEVERE|FATAL|CRITICAL|CRIT)"
# 2026-12-11 14:06:12,481 ERROR order-service 1.8.0 prod [trace_id=.. span_id=..] order.client - message
_APP_TEXT_RE = re.compile(
    rf"^{_TS_PREFIX}\s+{_LEVEL_WORD}\s+(?P<service>[a-z][\w-]*)\s+(?P<version>v?\d+(?:\.\d+)+\S*)\s+"
    r"(?P<env>[a-z]+)\s+(?:\[(?P<kv>[^\]]*)\]\s+)?(?P<logger>[\w.$-]+)\s+-\s+(?P<msg>.*)$")
# 2026-12-11 14:06:12.481 [http-nio-8080-exec-1] ERROR c.d.Payments - message   (Logback / log4j default)
_LOG4J_RE = re.compile(
    rf"^{_TS_PREFIX}\s+\[(?P<thread>[^\]]+)\]\s+{_LEVEL_WORD}\s+(?P<logger>[\w.$-]+)\s+-\s+(?P<msg>.*)$")
# 2026-12-11 14:06:12,481 - name - ERROR - message   (Python logging default formatter variant)
_PYLOG_RE = re.compile(rf"^{_TS_PREFIX}\s+-\s+(?P<logger>[\w.-]+)\s+-\s+{_LEVEL_WORD}\s+-\s+(?P<msg>.*)$")
# 2026-12-11T14:06:12Z ERROR message   /   2026-12-11 14:06:12 [ERROR] message
_GENERIC_TEXT_RE = re.compile(rf"^{_TS_PREFIX}\s+\[?{_LEVEL_WORD}\]?:?\s+(?P<msg>.*)$")
_LEVEL_FIRST_RE = re.compile(rf"^\[?{_LEVEL_WORD}\]?\s+{_TS_PREFIX}\s+(?P<msg>.*)$")
_KV_RE = re.compile(r"([\w.]+)=([^\s,;\]]+)")
# 12-11-2026 06:06:46.016 +0000 WARN  SSLOptions [1605 MainThread] - message   (Splunk's own splunkd.log)
_SPLUNKD_RE = re.compile(
    r"^(?P<mon>\d{2})-(?P<day>\d{2})-(?P<year>\d{4}) (?P<clock>\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?) (?P<tz>[+-]\d{4})\s+"
    rf"{_LEVEL_WORD}\s+(?P<logger>[\w:.$/-]+)(?:\s+\[(?P<thread>[^\]]+)\])?\s+-\s+(?P<msg>.*)$")


def _parse_text_line(line: str, default_service: str | None) -> dict[str, Any] | None:
    m = _SPLUNKD_RE.match(line)
    if m:
        d = m.groupdict()
        out = {"timestamp": f"{d['year']}-{d['mon']}-{d['day']}T{d['clock']}{d['tz']}", "level": d["level"],
               "logger": d["logger"], "message": d["msg"]}
        if d.get("thread"):
            out["thread"] = d["thread"]
        return out
    for regex in (_APP_TEXT_RE, _LOG4J_RE, _PYLOG_RE, _GENERIC_TEXT_RE, _LEVEL_FIRST_RE):
        m = regex.match(line)
        if m:
            d = {k: v for k, v in m.groupdict().items() if v is not None}
            out: dict[str, Any] = {"timestamp": d.get("ts"), "level": d.get("level"), "message": d.get("msg", "")}
            for key in ("service", "version", "env", "logger"):
                if d.get(key):
                    out[key] = d[key]
            if d.get("thread"):
                out["thread"] = d["thread"]
            kv = d.get("kv") or ""
            for k, v in _KV_RE.findall(kv):
                out[k] = v
            # trace ids written inline in the message: "trace_id=abc"
            for k, v in _KV_RE.findall(out["message"]):
                if k in ("trace_id", "traceId", "span_id", "request_id") and k not in out:
                    out[k] = v
            return out
    m = _SYSLOG5424_RE.match(line)
    if m:
        d = m.groupdict()
        sev = int(d["pri"]) % 8
        return {"timestamp": d["ts"], "level": _SYSLOG_SEVERITY[sev], "host": d["host"],
                "service": d["app"] if d["app"] != "-" else default_service, "message": d["msg"]}
    m = _SYSLOG3164_RE.match(line)
    if m:
        d = m.groupdict()
        level = _SYSLOG_SEVERITY[int(d["pri"]) % 8] if d.get("pri") else _guess_level(d["msg"])
        return {"timestamp": d["ts"], "level": level, "host": d["host"], "service": d["app"], "message": d["msg"]}
    return None


_LEVEL_IN_TEXT_RE = re.compile(r"\b(FATAL|CRITICAL|ERROR|SEVERE|WARN(?:ING)?|DEBUG|TRACE)\b")


def _guess_level(text: str) -> str:
    m = _LEVEL_IN_TEXT_RE.search(text)
    if m:
        return normalize_level(m.group(1))
    if re.search(r"\b(exception|failed|failure|refused|timed out|timeout)\b", text, re.I):
        return "ERROR"
    return "INFO"


# ---------------------------------------------------------------------------
# Format detection and multiline joining
# ---------------------------------------------------------------------------

_CONTINUATION_RE = re.compile(
    r"^(\s+|\t|at\s|Caused by:|\.\.\. \d+ more|Traceback \(most recent call last\)|"
    r"During handling of the above exception|The above exception was|"
    r"(?:[a-zA-Z_][\w$]*\.)*[A-Z][\w$]*(?:Error|Exception|Exit|Interrupt)(?::|$)|" + _LOWER_EXC + ")")


def detect_format(lines: Iterable[str]) -> str:
    """Return 'json', 'logfmt', 'syslog', 'text' or 'plain' for a sample of lines."""
    sample = [ln for ln in list(lines)[:200] if ln.strip()]
    if not sample:
        return "plain"
    starts = [ln for ln in sample if not _CONTINUATION_RE.match(ln)] or sample

    def share(pred) -> float:
        return sum(1 for ln in starts if pred(ln)) / len(starts)

    def is_json(ln: str) -> bool:
        s = ln.strip()
        if not (s.startswith("{") and s.endswith("}")):
            return False
        try:
            return isinstance(json.loads(s), dict)
        except ValueError:
            return False

    if share(is_json) >= 0.6:
        return "json"
    if share(lambda ln: len(parse_logfmt(ln)) >= 3 and ("level=" in ln or "msg=" in ln or "ts=" in ln)) >= 0.6:
        return "logfmt"
    if share(lambda ln: bool(_SYSLOG5424_RE.match(ln) or _SYSLOG3164_RE.match(ln))) >= 0.6:
        return "syslog"
    if share(lambda ln: _parse_text_line(ln, None) is not None) >= 0.5:
        return "text"
    return "plain"


def parse_line(line: str, fmt: str = "auto", *, default_service: str | None = None, source: str = "",
               source_type: str = "", defaults: dict[str, Any] | None = None) -> LogEvent | None:
    """Parse one record (no continuation handling). Returns None for blank lines."""
    if not line.strip():
        return None
    fmt = detect_format([line]) if fmt == "auto" else fmt
    record: dict[str, Any] | None = None
    if fmt == "json":
        try:
            obj = json.loads(line)
            record = obj if isinstance(obj, dict) else None
        except ValueError:
            record = None
    elif fmt == "logfmt":
        record = parse_logfmt(line) or None
    elif fmt in ("syslog", "text"):
        record = _parse_text_line(line, default_service)
    if record is None:
        record = _parse_text_line(line, default_service) or {
            "message": line.strip(), "level": _guess_level(line)}
    flat = _flatten(record)
    has_level = _first(flat, LEVEL_KEYS[:-1]) is not None or (
        _first(flat, ["status"]) is not None and not str(flat["status"]).strip().isdigit())
    if not has_level:
        record["level"] = _guess_level(str(record.get("message") or record.get("msg") or line))
    return parse_record(record, default_service=default_service, source=source, source_type=source_type,
                        raw=line.rstrip("\n"), defaults=defaults)


def parse_lines(lines: Iterable[str], fmt: str = "auto", *, default_service: str | None = None,
                source: str = "", source_type: str = "file", defaults: dict[str, Any] | None = None) -> list[LogEvent]:
    """Parse a stream of lines, joining stack-trace continuation lines to their record."""
    lines = [ln.rstrip("\r\n") for ln in lines]
    if fmt == "auto":
        fmt = detect_format(lines)
    events: list[LogEvent] = []
    for line in lines:
        if not line.strip():
            continue
        is_start = True
        if fmt != "json" and events and _CONTINUATION_RE.match(line):
            is_start = False
        elif fmt == "json" and events and not line.lstrip().startswith("{"):
            is_start = False
        if not is_start:
            prev = events[-1]
            prev.stack_trace = f"{prev.stack_trace}\n{line}" if prev.stack_trace else line
            prev.raw = f"{prev.raw}\n{line}" if prev.raw else line
            if line.strip() and _EXC_RE.match(line.strip()):
                exc = exception_type(prev.stack_trace)
                if exc:
                    prev.attributes["exception_type"] = exc
            continue
        ev = parse_line(line, fmt, default_service=default_service, source=source, source_type=source_type,
                        defaults=defaults)
        if ev is not None:
            events.append(ev)
    return events


def parse_text(text: str, fmt: str = "auto", **kwargs: Any) -> list[LogEvent]:
    return parse_lines(text.splitlines(), fmt, **kwargs)
