"""Splunk connector (read-only): SPL through the search export endpoint.

Config (``type: splunk``)::

    url: https://splunk.example.com:8089   # management port
    token: ${SPLUNK_TOKEN}                 # "Authorization: Bearer <token>", or username/password (basic)
    index: [app_logs]                      # one index or a list
    sourcetypes: []                        # optional
    service_field: service                 # field that holds the service name
    level_field: null                      # optional: filter levels on this field instead of terms
    verify_tls: true                       # ca_bundle: path/to/ca.pem
    allow_native: true                     # native SPL passthrough (deny-listed, always capped)
    extra_denied_commands: []              # more commands to refuse in native SPL

Only ``POST /services/search/v2/jobs/export`` (falling back to ``/services/search/jobs/export``) and
``GET /services/server/info`` are used. Native SPL is checked against a deny-list of commands that
write or have side effects, may not use macros or its own time range, and always gets ``| head N``.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from error_log_analyzer.connectors._common import (
    SafeDescribeMixin, epoch_s, filter_events, iso_ms, level_words, parse_raw, to_utc,
)
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery
from error_log_analyzer.pipeline.parse import normalize_level, parse_record, parse_timestamp

EXPORT_PATHS = ("/services/search/v2/jobs/export", "/services/search/jobs/export")
OUTPUT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%6N%:z"

#: SPL commands that write, delete, send or run something. Refused anywhere in native SPL.
DENIED_COMMANDS = frozenset({
    "collect", "summaryindex", "tscollect", "mcollect", "meventcollect",       # write to indexes
    "outputlookup", "outputcsv", "outputtext", "outputraw", "outputtelemetry",  # write files / lookups
    "delete",                                                                    # delete events
    "sendemail", "sendalert",                                                    # notifications / alert actions
    "run", "script", "runshellscript",                                           # run scripts
    "map",               # runs arbitrary searches per result, including saved searches with side effects
    "savedsearch",       # runs a saved search whose SPL (and alert actions) cannot be vetted
    "dump",              # writes result files on the search head
    "dbxoutput",         # DB Connect writes to databases
    "snowincident", "snowevent", "snowalert",                                    # ServiceNow add-on writes
})
#: command name prefixes refused as well (``output*``, ``send*``)
DENIED_PREFIXES = ("output", "send")

_COMMAND_RE = re.compile(r"(?:^|[|\[])\s*([A-Za-z_][\w-]*)")
_REST_RE = re.compile(r"(?:^|[|\[])\s*rest\b([^|\]]*)", re.I)
_REST_METHOD_RE = re.compile(r"\bmethod\s*=\s*\"?([A-Za-z]+)", re.I)
_TIME_MOD_RE = re.compile(r"\b(earliest|latest|_index_earliest|_index_latest|starttime|endtime)\s*=", re.I)
_FIELD_RE = re.compile(r"^[A-Za-z_][\w.:-]*$")


def validate_spl(spl: str, extra_denied: tuple[str, ...] | set[str] = ()) -> None:
    """Raise ``ConnectorError`` if native SPL could write or change anything, or escape the time window.

    The check is deliberately conservative: it looks at every word that follows a pipe or a
    subsearch bracket, even inside quoted strings, so a refusal can be a false positive but a
    write command cannot hide in a string.
    """
    if not spl or not spl.strip():
        raise ConnectorError("native SPL is empty")
    denied = {c.lower() for c in DENIED_COMMANDS} | {c.lower() for c in extra_denied}
    for m in _COMMAND_RE.finditer(spl):
        cmd = m.group(1).lower()
        if cmd in denied or cmd.startswith(DENIED_PREFIXES):
            raise ConnectorError(f"native SPL refused: '{cmd}' writes or has side effects (the analyzer is read-only)")
    for m in _REST_RE.finditer(spl):
        method = _REST_METHOD_RE.search(m.group(1))
        if method and method.group(1).lower() != "get":
            raise ConnectorError(f"native SPL refused: 'rest' with method={method.group(1)} (only GET is allowed)")
    if "`" in spl:
        raise ConnectorError("native SPL refused: macros (`...`) can expand to commands that cannot be vetted")
    if _TIME_MOD_RE.search(spl):
        raise ConnectorError("native SPL refused: do not set earliest/latest in the query; "
                             "the analyzer applies the selected time window")


def spl_quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _or_group(terms: list[str]) -> str:
    return terms[0] if len(terms) == 1 else "(" + " OR ".join(terms) + ")"


def _parse_splunk_time(value: Any) -> Any:
    if isinstance(value, str):
        v = value.strip()
        for suffix in (" GMT", " UTC", " Z"):
            if v.endswith(suffix):
                return v[: -len(suffix)] + "Z"
        return v
    return value


def _source_name(source: Any) -> str | None:
    if not source:
        return None
    s = str(source)
    name = PureWindowsPath(s).name if "\\" in s else PurePosixPath(s).name
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem or s


@register("splunk")
class SplunkSource(SafeDescribeMixin, LogSource):
    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        headers, auth = auth_from_config(config)
        self.http = HttpSession(
            config, product="Splunk", base_url=str(config.get("url", "")), headers=headers, auth=auth,
            read_only_posts=(r"/services/search(?:/v2)?/jobs/export",),
            auth_hint="check token or username/password")
        idx = config.get("index") or config.get("indexes") or []
        self.indexes: list[str] = [idx] if isinstance(idx, str) else [str(i) for i in idx]
        st = config.get("sourcetypes") or config.get("sourcetype") or []
        self.sourcetypes: list[str] = [st] if isinstance(st, str) else [str(s) for s in st]
        self.service_field: str = str(config.get("service_field") or "service")
        self.level_field: str | None = config.get("level_field") or None
        for fld in (self.service_field, self.level_field):
            if fld and not _FIELD_RE.match(fld):
                raise ConnectorError(f"Splunk: invalid field name {fld!r}")
        self.allow_native = bool(config.get("allow_native", True))
        self.extra_denied = tuple(str(c).lower() for c in config.get("extra_denied_commands", []) or [])
        self.fmt = str(config.get("format", "auto"))
        self._export_path: str | None = None

    # -- query building ------------------------------------------------------

    def build_spl(self, query: LogQuery) -> str:
        n = int(query.max_rows)
        if query.native:
            if not self.allow_native:
                raise ConnectorError("Splunk: native SPL is disabled for this source (allow_native: false)")
            spl = query.native.strip()
            validate_spl(spl, self.extra_denied)
            if not spl.startswith("|") and not re.match(r"(?i)search\b", spl):
                spl = f"search {spl}"
            return f"{spl} | head {n}"
        terms: list[str] = []
        if self.indexes:
            terms.append(_or_group([f"index={spl_quote(i)}" for i in self.indexes]))
        if self.sourcetypes:
            terms.append(_or_group([f"sourcetype={spl_quote(s)}" for s in self.sourcetypes]))
        if query.services:
            alts: list[str] = []
            for svc in query.services:
                alts += [f"{self.service_field}={spl_quote(svc)}", f"source={spl_quote('*' + svc + '*')}",
                         spl_quote(svc)]
            terms.append(_or_group(alts))
        if query.levels:
            if self.level_field:
                words = level_words(query.levels)
                terms.append(f"{self.level_field} IN (" + ", ".join(spl_quote(w) for w in words) + ")")
            else:
                terms.append(_or_group([w.upper() for w in level_words(query.levels, include_short=False)]))
        if query.text:
            terms.append(spl_quote(query.text))
        if query.text_any:
            terms.append(_or_group([spl_quote(t) for t in query.text_any]))
        if query.trace_ids:
            terms.append(_or_group([spl_quote(t) for t in query.trace_ids]))
        if not terms:
            terms.append("index=*")
        fields = ["_time", "_raw", "host", "source", "sourcetype", "index", self.service_field]
        if self.level_field:
            fields.append(self.level_field)
        return f"search {' '.join(terms)} | head {n} | fields {' '.join(dict.fromkeys(fields))}"

    def export_params(self, query: LogQuery) -> dict[str, str]:
        return {
            "search": self.build_spl(query),
            "output_mode": "json",
            "earliest_time": epoch_s(query.start),
            "latest_time": epoch_s(query.end),
            "output_time_format": OUTPUT_TIME_FORMAT,
        }

    def render_query(self, query: LogQuery) -> str:
        params = self.export_params(query)
        return (f"{params['search']}\n"
                f"-- time range: {iso_ms(query.start)} to {iso_ms(query.end)} "
                f"(earliest_time={params['earliest_time']}, latest_time={params['latest_time']})")

    # -- fetching -------------------------------------------------------------

    def _export(self, params: dict[str, str], max_rows: int) -> list[dict[str, Any]]:
        paths = [self._export_path] if self._export_path else list(EXPORT_PATHS)
        for i, path in enumerate(paths):
            last = i == len(paths) - 1
            rows: list[dict[str, Any]] = []
            errors: list[str] = []
            with self.http.stream("POST", path, data=params,
                                  ok_statuses=() if last else (404,)) as resp:
                if resp.status_code == 404 and not last:
                    continue
                self._export_path = path
                for line in resp.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    for msg in obj.get("messages") or []:
                        if isinstance(msg, dict) and str(msg.get("type", "")).upper() in ("FATAL", "ERROR"):
                            errors.append(str(msg.get("text", "")))
                    result = obj.get("result")
                    if isinstance(result, dict) and not obj.get("preview", False):
                        rows.append(result)
                        if len(rows) >= max_rows:
                            break
            if errors and not rows:
                raise ConnectorError("Splunk search failed: " + "; ".join(errors)[:300])
            return rows
        return []

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        params = self.export_params(query)
        rows = self._export(params, query.max_rows)
        events = [ev for ev in (self._to_event(r) for r in rows) if ev is not None]
        if query.levels and not query.native and not self.level_field:
            events = filter_events(events, query, window=False, services=False, text=False, trace_ids=False)
        events.sort(key=lambda e: to_utc(e.timestamp))
        return events[: query.max_rows]

    def _to_event(self, r: dict[str, Any]) -> LogEvent | None:
        raw = r.get("_raw")
        host = r.get("host")
        if isinstance(host, list):
            host = host[0] if host else None
        ev = parse_raw(str(raw), self.fmt, source_type="splunk", defaults={"host": host}) if raw else None
        if ev is None:
            visible = {k: v for k, v in r.items() if not k.startswith("_") or k == "_time"}
            ev = parse_record(visible, source_type="splunk")
        if r.get("_time"):
            ev.timestamp = parse_timestamp(_parse_splunk_time(r["_time"]), ev.timestamp)
        svc = r.get(self.service_field)
        if isinstance(svc, list):
            svc = svc[0] if svc else None
        if svc:
            ev.service = str(svc)
        elif ev.service in ("", "unknown"):
            ev.service = _source_name(r.get("source")) or ev.service
        if self.level_field and r.get(self.level_field):
            lvl = r[self.level_field]
            ev.level = normalize_level(lvl[0] if isinstance(lvl, list) else lvl)
        for key in ("index", "source", "sourcetype"):
            if r.get(key):
                ev.attributes[f"splunk.{key}"] = r[key]
        if ev.host is None and host:
            ev.host = str(host)
        return ev

    # -- status ---------------------------------------------------------------

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            data = self.http.get_json("/services/server/info", params={"output_mode": "json"})
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        latency = (time.perf_counter() - t0) * 1000
        content = ((data.get("entry") or [{}])[0] or {}).get("content", {}) if isinstance(data, dict) else {}
        version = content.get("version")
        server = content.get("serverName") or ""
        idx = ", ".join(self.indexes) or "default indexes"
        return ConnectionStatus(ok=True, version=version, latency_ms=latency,
                                detail=f"Splunk {version or '?'} {server}".strip() + f"; searching {idx}")

    def close(self) -> None:
        self.http.close()
