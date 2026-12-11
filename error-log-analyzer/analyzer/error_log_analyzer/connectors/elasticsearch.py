"""Elasticsearch / OpenSearch connector (read-only): ``POST /{index}/_search`` with a bool query.

Config (``type: elasticsearch`` or ``type: opensearch``)::

    url: https://es.example.com:9200
    index: logs-*                     # index, alias, data stream or pattern (comma-separated allowed)
    api_key: ${ES_API_KEY}            # "Authorization: ApiKey <key>", or username/password, or token (Bearer)
    verify_tls: true                  # ca_bundle: path/to/ca.pem
    timestamp_field: "@timestamp"
    level_field: log.level
    service_field: service.name
    message_field: message
    trace_field: trace.id
    allow_native: true                # query.native = JSON of a query object; scripts are refused

Only ``GET /``, ``GET /{index}/_count`` and ``POST /{index}/_search`` are used.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote

from error_log_analyzer.connectors._common import (
    SafeDescribeMixin, apply_overrides, epoch_ms, filter_events, flatten, get_path, iso_ms, level_words, parse_raw,
    to_utc,
)
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery
from error_log_analyzer.pipeline.parse import LEVEL_KEYS, parse_record, parse_timestamp

MAX_RESULT_WINDOW = 10_000
_INDEX_RE = re.compile(r'^[^\s/\\?"<>|#]+$')


def _case_variants(word: str) -> list[str]:
    return list(dict.fromkeys([word.lower(), word.upper(), word.capitalize()]))


@register("elasticsearch")
class ElasticsearchSource(SafeDescribeMixin, LogSource):
    product = "Elasticsearch"

    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        headers, auth = auth_from_config(config, api_key_scheme="ApiKey")
        self.index = str(config.get("index") or "logs-*").replace(" ", "")
        if not _INDEX_RE.match(self.index) or self.index.startswith("_"):
            raise ConnectorError(f"{self.product}: invalid index pattern {self.index!r}")
        self._index_path = "/" + quote(self.index, safe="*,-.+")
        self.http = HttpSession(
            config, product=self.product, base_url=str(config.get("url", "")), headers=headers, auth=auth,
            read_only_posts=(r"/[^/_][^/]*/_search",), auth_hint="check api_key or username/password")
        self.timestamp_field = str(config.get("timestamp_field") or "@timestamp")
        self.level_field = str(config.get("level_field") or "log.level")
        self.service_field = str(config.get("service_field") or "service.name")
        self.message_field = str(config.get("message_field") or "message")
        self.trace_field = str(config.get("trace_field") or "trace.id")
        self.allow_native = bool(config.get("allow_native", True))
        self.fmt = str(config.get("format", "auto"))

    # -- query building ------------------------------------------------------

    def _native_query(self, native: str) -> dict[str, Any]:
        if not self.allow_native:
            raise ConnectorError(f"{self.product}: native queries are disabled for this source (allow_native: false)")
        if "script" in native.lower():
            raise ConnectorError(f"{self.product}: native queries may not use scripts")
        try:
            obj = json.loads(native)
        except ValueError:
            raise ConnectorError(f"{self.product}: native query must be JSON (a query object)") from None
        if isinstance(obj, dict) and "query" in obj:
            obj = obj["query"]
        if not isinstance(obj, dict) or not obj:
            raise ConnectorError(f"{self.product}: native query must be a JSON object such as "
                                 '{"match": {"message": "timeout"}}')
        return obj

    def build_body(self, query: LogQuery) -> dict[str, Any]:
        filters: list[dict[str, Any]] = [{"range": {self.timestamp_field: {
            "gte": epoch_ms(query.start), "lt": epoch_ms(query.end), "format": "epoch_millis"}}}]
        if query.native:
            filters.append(self._native_query(query.native))
        else:
            if query.services:
                filters.append({"bool": {"should": [{"match_phrase": {self.service_field: s}} for s in query.services],
                                         "minimum_should_match": 1}})
            if query.levels:
                should = [{"match": {self.level_field: {"query": v}}}
                          for w in level_words(query.levels) for v in _case_variants(w)]
                filters.append({"bool": {"should": should, "minimum_should_match": 1}})
            if query.text:
                filters.append({"simple_query_string": {"query": query.text, "fields": [self.message_field],
                                                        "default_operator": "and", "lenient": True}})
            if query.text_any:
                filters.append({"bool": {"should": [{"match_phrase": {self.message_field: t}} for t in query.text_any],
                                         "minimum_should_match": 1}})
            if query.trace_ids:
                filters.append({"bool": {"should": [{"match_phrase": {self.trace_field: t}} for t in query.trace_ids],
                                         "minimum_should_match": 1}})
        return {
            "size": max(1, min(int(query.max_rows), MAX_RESULT_WINDOW)),
            "sort": [{self.timestamp_field: {"order": "asc", "unmapped_type": "date"}}],
            "track_total_hits": False,
            "query": {"bool": {"filter": filters}},
        }

    def search_request(self, query: LogQuery) -> tuple[str, dict[str, str], dict[str, Any]]:
        return (f"{self._index_path}/_search", {"ignore_unavailable": "true", "allow_no_indices": "true"},
                self.build_body(query))

    def render_query(self, query: LogQuery) -> str:
        path, params, body = self.search_request(query)
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        return (f"POST {path}?{qs}   (index: {self.index}; {iso_ms(query.start)} to {iso_ms(query.end)})\n"
                + json.dumps(body, indent=2))

    # -- fetching -------------------------------------------------------------

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        path, params, body = self.search_request(query)
        data = self.http.json(self.http.post(path, params=params, json=body))
        if not isinstance(data, dict):
            raise ConnectorError(f"{self.product} returned an unexpected response")
        shards = data.get("_shards") or {}
        if shards.get("failed") and not shards.get("successful"):
            reason = ""
            for f in shards.get("failures") or []:
                reason = str((f.get("reason") or {}).get("reason") or "")
                if reason:
                    break
            raise ConnectorError(f"{self.product} search failed on all shards: {reason[:200]}")
        events = []
        for hit in (data.get("hits") or {}).get("hits") or []:
            ev = self._to_event(hit)
            if ev is not None:
                events.append(ev)
        if query.services and not query.native:
            # match_phrase on an analysed text field also matches "svc-other" for "svc": keep exact names only
            events = filter_events(events, query, window=False, levels=False, text=False, trace_ids=False)
        events.sort(key=lambda e: to_utc(e.timestamp))
        return events

    def _to_event(self, hit: dict[str, Any]) -> LogEvent | None:
        src = hit.get("_source") or {}
        if not isinstance(src, dict):
            return None
        ts_val = get_path(src, self.timestamp_field)
        lvl_val = get_path(src, self.level_field)
        svc_val = get_path(src, self.service_field)
        msg_val = get_path(src, self.message_field)
        trace_val = get_path(src, self.trace_field)
        flat_keys = set(flatten(src))
        has_level = lvl_val not in (None, "") or any(k in flat_keys for k in LEVEL_KEYS)
        raw_line = msg_val if isinstance(msg_val, str) and msg_val.strip() else get_path(src, "event.original")
        doc_ev = parse_record(src, source_type=self.type)
        if not has_level and isinstance(raw_line, str) and raw_line.strip():
            # A shipper stored the raw line only (no level field): parse the line itself.
            defaults: dict[str, Any] = {"host": doc_ev.host, "env": doc_ev.env, "version": doc_ev.version,
                                        "trace_id": doc_ev.trace_id}
            if ts_val not in (None, ""):
                defaults["timestamp"] = parse_timestamp(ts_val)
            ev = parse_raw(raw_line, self.fmt, source_type=self.type,
                           defaults={k: v for k, v in defaults.items() if v is not None}) or doc_ev
            ev.attributes = {**doc_ev.attributes, **ev.attributes}
            if ev.service in ("", "unknown") and doc_ev.service not in ("", "unknown"):
                ev.service = doc_ev.service
            apply_overrides(ev, {"timestamp": ts_val, "service": svc_val, "trace_id": trace_val})
        else:
            ev = doc_ev
            apply_overrides(ev, {"timestamp": ts_val, "level": lvl_val, "service": svc_val,
                                 "message": msg_val, "trace_id": trace_val})
        for path in (self.timestamp_field, self.level_field, self.service_field, self.message_field,
                     self.trace_field):
            ev.attributes.pop(path, None)
        if hit.get("_index"):
            ev.attributes["es.index"] = hit["_index"]
        if hit.get("_id"):
            ev.attributes["es.id"] = hit["_id"]
        return ev

    # -- status ---------------------------------------------------------------

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        version = None
        name = self.product
        try:
            info = self.http.get_json("/")
            ver = (info or {}).get("version") or {}
            version = ver.get("number")
            if ver.get("distribution") == "opensearch":
                name = "OpenSearch"
        except ConnectorError as exc:
            if " 403" not in str(exc):  # a read-only API key may lack cluster monitor; _count still tells us
                return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        try:
            data = self.http.get_json(f"{self._index_path}/_count",
                                      params={"ignore_unavailable": "true", "allow_no_indices": "true"})
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), version=version,
                                    latency_ms=(time.perf_counter() - t0) * 1000)
        count = int((data or {}).get("count", 0))
        match = (f"index pattern '{self.index}' matches {count} documents" if count
                 else f"index pattern '{self.index}' matches no documents yet")
        return ConnectionStatus(ok=True, version=version, latency_ms=(time.perf_counter() - t0) * 1000,
                                detail=f"{name} {version or '?'}; {match}")

    def close(self) -> None:
        self.http.close()


@register("opensearch")
class OpenSearchSource(ElasticsearchSource):
    """Same API as Elasticsearch for everything this connector uses."""

    product = "OpenSearch"
