"""Generic REST/JSON log source (``type: http``) for products without a dedicated connector
(Datadog, New Relic, Dynatrace, Sumo Logic, an internal log API, ...).

Config::

    method: POST                       # GET or POST (POST only to a read/search endpoint)
    url: https://api.datadoghq.com/api/v2/logs/events/search
    headers: {DD-API-KEY: ${DD_API_KEY}}
    auth: {type: bearer, token: ${TOKEN}}       # or {type: basic, username, password}
                                                # or {type: header, header_name: X-Api-Key, token: ${KEY}}
    params: {from: "{start_ms}"}       # query string, templated
    body: {filter: {from: "{start_iso}", to: "{end_iso}", query: "{query}"}, page: {limit: "{max_rows}"}}
    results_path: data                 # dot path to the list of results
    field_map: {timestamp: attributes.timestamp, message: attributes.message, service: attributes.service}
    line_field: null                   # parse this field as a raw log line instead
    next_page_path: meta.page.after    # cursor (or next URL) in the response
    page_param: page.cursor            # where the cursor goes: body dot path (POST) or query param (GET)
    max_pages: 10
    default_query: ""                  # the {query} placeholder when no native query is given
    query_parts:                       # optional: build {query} from the filters
      services: "service:({values})"
      levels: "status:({values})"
      level_values: {WARN: warn, ERROR: error, FATAL: [critical, emergency]}
      text: '"{value}"'

Placeholders (in params and body, recursively): {start_iso} {end_iso} {start_epoch} {end_epoch} {start_ms}
{end_ms} {start_ns} {end_ns} {query} {max_rows} {services} {levels} {text}. A value that is exactly
one placeholder keeps its type (``"{max_rows}"`` -> 500).
"""

from __future__ import annotations

import copy
import json
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from error_log_analyzer.connectors._common import (
    SafeDescribeMixin, build_query_string, filter_events, get_path, in_window, item_has_timestamp, iso_ms,
    map_item, render_template, scrub, set_path, template_context, to_utc,
)
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery, utcnow

DEFAULT_CLIENT_FILTERS = ("window", "levels", "services", "trace_ids")


def auth_block(config: dict[str, Any]) -> tuple[dict[str, str], httpx.Auth | None]:
    """Headers/auth from an ``auth: {type: bearer|basic|header, ...}`` block (or top-level token/username)."""
    auth_cfg = config.get("auth")
    if not auth_cfg:
        return auth_from_config(config)
    if not isinstance(auth_cfg, dict):
        raise ConnectorError("auth must be a mapping such as {type: bearer, token: ${TOKEN}}")
    kind = str(auth_cfg.get("type", "bearer")).lower()
    token = str(auth_cfg.get("token") or "")
    if kind == "bearer":
        return ({"Authorization": f"Bearer {token}"} if token else {}), None
    if kind == "basic":
        return {}, httpx.BasicAuth(str(auth_cfg.get("username", "")), str(auth_cfg.get("password", "")))
    if kind == "header":
        name = auth_cfg.get("header_name") or auth_cfg.get("header")
        if not name:
            raise ConnectorError("auth type 'header' needs header_name")
        prefix = auth_cfg.get("prefix")
        if not token:
            return {}, None
        return {str(name): f"{prefix} {token}" if prefix else token}, None
    raise ConnectorError(f"unknown auth type {kind!r} (use bearer, basic or header)")


class ResultMapper:
    """Shared by the http and mcp sources: results_path + field_map/line_field -> LogEvents."""

    def __init__(self, config: dict[str, Any], source_type: str):
        self.results_path: str | None = config.get("results_path") or None
        self.field_map: dict[str, str] = {str(k): str(v) for k, v in (config.get("field_map") or {}).items()}
        self.line_field: str | None = config.get("line_field") or None
        self.fmt = str(config.get("format") or "auto")
        self.default_service: str | None = config.get("service") or None
        self.source_type = source_type
        self.client_filters = set(config.get("client_filters") or DEFAULT_CLIENT_FILTERS)

    def items(self, data: Any) -> list[Any]:
        items = get_path(data, self.results_path) if self.results_path else data
        if items is None:
            return []
        if isinstance(items, dict):
            for key in ("results", "result", "data", "events", "logs", "items", "hits"):
                if isinstance(items.get(key), list) and not self.results_path:
                    return items[key]
            return [items]
        if isinstance(items, str):
            return [ln for ln in items.splitlines() if ln.strip()]
        return list(items) if isinstance(items, list) else []

    def events(self, items: list[Any]) -> list[tuple[LogEvent, bool]]:
        out = []
        for item in items:
            ev = map_item(item, self.field_map, line_field=self.line_field, fmt=self.fmt,
                          default_service=self.default_service, source_type=self.source_type)
            if ev is not None:
                out.append((ev, item_has_timestamp(item, self.field_map)))
        return out

    def finish(self, pairs: list[tuple[LogEvent, bool]], query: LogQuery) -> list[LogEvent]:
        f = self.client_filters
        kept = [ev for ev, has_ts in pairs if not ("window" in f and has_ts) or in_window(ev, query)]
        kept = filter_events(kept, query, window=False, levels="levels" in f, services="services" in f,
                             text="text" in f, trace_ids="trace_ids" in f)
        kept.sort(key=lambda e: to_utc(e.timestamp))
        return kept[: query.max_rows]


@register("http")
class HttpSource(SafeDescribeMixin, LogSource):
    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        self.method = str(config.get("method") or "GET").upper()
        if self.method not in ("GET", "POST"):
            raise ConnectorError(f"HTTP source '{name}': method must be GET or POST (read-only), not {self.method}")
        url = str(config.get("url") or "")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ConnectorError(f"HTTP source '{name}': url must be an absolute http(s) URL")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.path = parts.path or "/"
        self.url_query = parts.query
        headers, auth = auth_block(config)
        headers = {**{str(k): str(v) for k, v in (config.get("headers") or {}).items()}, **headers}
        product = str(config.get("product") or f"HTTP source '{name}'")
        posts = (self._path_regex(self.path),) if self.method == "POST" else ()
        self.http = HttpSession(config, product=product, base_url=self.origin, headers=headers, auth=auth,
                                read_only_posts=posts, auth_hint="check the API key / token in auth or headers")
        self.params = config.get("params") or {}
        self.body = config.get("body")
        self.mapper = ResultMapper(config, "http")
        self.next_page_path: str | None = config.get("next_page_path") or None
        self.page_param: str | None = config.get("page_param") or None
        self.max_pages = max(1, int(config.get("max_pages", 10)))
        self.query_parts = config.get("query_parts") or None
        self.default_query = str(config.get("default_query") or "")

    @staticmethod
    def _path_regex(path: str) -> str:
        import re
        return re.escape(path)

    # -- request building --------------------------------------------------------

    def build_request(self, query: LogQuery) -> tuple[dict[str, Any], Any]:
        ctx = template_context(query, build_query_string(query, self.query_parts, self.default_query))
        params = render_template(copy.deepcopy(self.params), ctx)
        body = render_template(copy.deepcopy(self.body), ctx) if self.body is not None else None
        return params, body

    def _target(self) -> str:
        return self.path + (f"?{self.url_query}" if self.url_query else "")

    def render_query(self, query: LogQuery) -> str:
        params, body = self.build_request(query)
        lines = [f"{self.method} {self.origin}{self._target()}"]
        if params:
            lines.append("params: " + json.dumps(params, default=str))
        if body is not None:
            lines.append(json.dumps(body, indent=2, default=str))
        lines.append(f"-- time range: {iso_ms(query.start)} to {iso_ms(query.end)}, max_rows={query.max_rows}")
        return scrub("\n".join(lines), self.http.secrets)

    # -- fetching -------------------------------------------------------------

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        params, body = self.build_request(query)
        target = self._target()
        pairs: list[tuple[LogEvent, bool]] = []
        token: Any = None
        for _page in range(self.max_pages):
            kwargs: dict[str, Any] = {"params": params or None}
            if self.method == "POST" and body is not None:
                kwargs["json"] = body
            resp = self.http.request(self.method, target, **kwargs)
            data = self.http.json(resp)
            pairs.extend(self.mapper.events(self.mapper.items(data)))
            if len(pairs) >= query.max_rows or not self.next_page_path:
                break
            nxt = get_path(data, self.next_page_path)
            if nxt in (None, "", [], {}) or nxt == token:
                break
            token = nxt
            if isinstance(nxt, str) and nxt.startswith(("http://", "https://")):
                np = urlsplit(nxt)
                if f"{np.scheme}://{np.netloc}" != self.origin:
                    break  # never send credentials to another host
                target, params = np.path + (f"?{np.query}" if np.query else ""), None
            elif self.page_param:
                if self.method == "POST" and isinstance(body, dict):
                    set_path(body, self.page_param, nxt)
                else:
                    params = {**(params or {}), self.page_param: nxt}
            else:
                break
        return self.mapper.finish(pairs, query)

    # -- status ---------------------------------------------------------------

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            if self.config.get("test_url"):
                tp = urlsplit(str(self.config["test_url"]))
                if f"{tp.scheme}://{tp.netloc}" != self.origin:
                    raise ConnectorError("test_url must be on the same host as url")
                self.http.get(tp.path + (f"?{tp.query}" if tp.query else ""))
                detail = "test_url answered"
            else:
                now = utcnow()
                events = self._fetch(LogQuery(start=now - timedelta(minutes=15), end=now, max_rows=5))
                detail = f"search answered; {len(events)} sample event(s) in the last 15 minutes"
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        return ConnectionStatus(ok=True, detail=detail, latency_ms=(time.perf_counter() - t0) * 1000)

    def close(self) -> None:
        self.http.close()
