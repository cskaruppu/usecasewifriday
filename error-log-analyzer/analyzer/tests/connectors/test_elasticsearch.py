from __future__ import annotations

import json

import httpx
import pytest
import respx

from error_log_analyzer.connectors._common import epoch_ms
from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.elasticsearch import ElasticsearchSource, OpenSearchSource
from error_log_analyzer.connectors.registry import build_source

from .conftest import FIXTURES, SECRET, T0, T1, make_query

URL = "https://es.test:9200"
SEARCH = f"{URL}/logs-%2A/_search"


def es(**cfg):
    base = {"name": "es-test", "type": "elasticsearch", "url": URL, "api_key": SECRET}
    base.update(cfg)
    return build_source(base)


def fixture_json():
    return json.loads((FIXTURES / "es_search.json").read_text())


def search_route():
    return respx.post(url__regex=rf"{URL}/logs-(\*|%2A)/_search.*")


@respx.mock
def test_request_construction():
    route = search_route().mock(return_value=httpx.Response(200, json={"hits": {"hits": []}}))
    es().fetch(make_query(services=["payments-api", "orders-api"], levels=["error"], text="pool timeout",
                          trace_ids=["t-1"], max_rows=123))
    req = route.calls.last.request
    assert req.method == "POST"
    assert req.headers["Authorization"] == f"ApiKey {SECRET}"
    assert req.url.params["ignore_unavailable"] == "true" and req.url.params["allow_no_indices"] == "true"
    body = json.loads(req.content)
    assert body["size"] == 123 and body["track_total_hits"] is False
    assert body["sort"] == [{"@timestamp": {"order": "asc", "unmapped_type": "date"}}]
    filters = body["query"]["bool"]["filter"]
    assert filters[0] == {"range": {"@timestamp": {"gte": epoch_ms(T0), "lt": epoch_ms(T1), "format": "epoch_millis"}}}
    services = filters[1]["bool"]["should"]
    assert {"match_phrase": {"service.name": "payments-api"}} in services and len(services) == 2
    levels = [s["match"]["log.level"]["query"] for s in filters[2]["bool"]["should"]]
    assert {"error", "ERROR", "Error", "err", "ERR", "severe"} <= set(levels)
    assert filters[3]["simple_query_string"]["query"] == "pool timeout"
    assert filters[3]["simple_query_string"]["fields"] == ["message"]
    assert filters[4]["bool"]["should"] == [{"match_phrase": {"trace.id": "t-1"}}]


@respx.mock
def test_size_never_exceeds_10000():
    route = search_route().mock(return_value=httpx.Response(200, json={"hits": {"hits": []}}))
    es(max_rows=50_000).fetch(make_query(max_rows=50_000))
    assert json.loads(route.calls.last.request.content)["size"] == 10_000


@respx.mock
def test_parse_hits_nested_ecs_raw_line_and_flat_docs():
    search_route().mock(return_value=httpx.Response(200, json=fixture_json()))
    events = es().fetch(make_query())
    assert len(events) == 3
    ecs, raw, flat = events
    assert ecs.level == "ERROR" and ecs.service == "payments-api" and ecs.version == "2.3.1"
    assert ecs.env == "prod" and ecs.host == "pay-1" and ecs.trace_id == "t-100" and ecs.span_id == "s-100"
    assert "HikariPool.getConnection" in ecs.stack_trace
    assert ecs.message == "Connection is not available, request timed out after 30000ms"
    assert ecs.attributes["es.index"].startswith(".ds-logs-app") and ecs.attributes["es.id"] == "a1"
    assert ecs.attributes["labels.team"] == "payments"
    # message holds a raw line and the doc has no level: parsed from the line
    assert raw.level == "ERROR" and raw.service == "orders-api" and raw.trace_id == "t-200"
    assert raw.message == "Upstream payments-api returned 503" and raw.host == "ord-1"
    assert raw.timestamp.isoformat() == "2026-12-11T10:03:30+00:00"
    # flat dotted keys
    assert flat.level == "WARN" and flat.service == "inventory-api" and flat.trace_id == "t-300"
    assert all(e.source == "es-test" and e.source_type == "elasticsearch" for e in events)


@respx.mock
def test_service_filter_is_exact_after_match_phrase():
    hits = {"hits": {"hits": [
        {"_source": {"@timestamp": "2026-12-11T10:01:00Z", "log": {"level": "error"}, "service": {"name": n},
                     "message": "x"}} for n in ("pay", "pay-other", "PAY")]}}
    search_route().mock(return_value=httpx.Response(200, json=hits))
    assert [e.service for e in es().fetch(make_query(services=["pay"]))] == ["pay", "PAY"]


@respx.mock
def test_field_overrides():
    doc = {"hits": {"hits": [{"_id": "x", "_index": "app", "_source": {
        "ts": "2026-12-11T10:10:00Z", "sev": "fatal", "app": {"id": "billing"}, "text": "boom", "tid": "abc"}}]}}
    route = respx.post(url__regex=rf"{URL}/app-logs/_search.*").mock(return_value=httpx.Response(200, json=doc))
    src = es(index="app-logs", timestamp_field="ts", level_field="sev", service_field="app.id", message_field="text",
             trace_field="tid")
    [ev] = src.fetch(make_query(levels=["FATAL"], services=["billing"]))
    body = json.loads(route.calls.last.request.content)
    assert "ts" in body["query"]["bool"]["filter"][0]["range"]
    assert body["sort"][0] == {"ts": {"order": "asc", "unmapped_type": "date"}}
    assert ev.level == "FATAL" and ev.service == "billing" and ev.message == "boom" and ev.trace_id == "abc"
    assert ev.timestamp.isoformat() == "2026-12-11T10:10:00+00:00"


@respx.mock
def test_native_query_is_combined_with_the_window():
    route = search_route().mock(return_value=httpx.Response(200, json={"hits": {"hits": []}}))
    native = {"bool": {"must": [{"match": {"message": "timeout"}}]}}
    es().fetch(make_query(native=json.dumps(native), services=["ignored"]))
    filters = json.loads(route.calls.last.request.content)["query"]["bool"]["filter"]
    assert "range" in filters[0] and filters[1] == native and len(filters) == 2
    es().fetch(make_query(native=json.dumps({"query": native, "size": 99999})))
    body = json.loads(route.calls.last.request.content)
    assert body["query"]["bool"]["filter"][1] == native and body["size"] == 5000


@pytest.mark.parametrize("native", [
    '{"script": {"script": {"source": "doc.x.value > 1"}}}',
    '{"function_score": {"script_score": {"script": "1"}}}',
    '{"bool": {"filter": {"SCRIPT": {}}}}',
])
def test_native_scripts_are_rejected(native):
    with pytest.raises(ConnectorError, match="scripts"):
        es().build_body(make_query(native=native))


def test_native_must_be_json_object():
    with pytest.raises(ConnectorError, match="JSON"):
        es().build_body(make_query(native="message:timeout"))
    with pytest.raises(ConnectorError):
        es().build_body(make_query(native="[1, 2]"))


def test_invalid_index_is_rejected():
    for bad in ("logs/_delete_by_query", "_all", "logs?x=1", 'a"b'):
        with pytest.raises(ConnectorError, match="invalid index"):
            es(index=bad)


@respx.mock
def test_http_errors():
    search_route().mock(return_value=httpx.Response(401, json={"error": {"type": "security_exception"}}))
    with pytest.raises(ConnectorError) as err:
        es().fetch(make_query())
    assert str(err.value) == "Elasticsearch returned 401: check api_key or username/password"
    search_route().mock(return_value=httpx.Response(400, json={"error": {"root_cause": [
        {"type": "parsing_exception", "reason": "unknown query [mtch]"}]}}))
    with pytest.raises(ConnectorError, match=r"returned 400: .*unknown query \[mtch\]"):
        es().fetch(make_query())
    search_route().mock(return_value=httpx.Response(503, text="unavailable"))
    with pytest.raises(ConnectorError, match="returned 503: server error"):
        es().fetch(make_query())
    search_route().mock(return_value=httpx.Response(200, json={"_shards": {"total": 1, "successful": 0, "failed": 1,
        "failures": [{"reason": {"reason": "No mapping found"}}]}, "hits": {"hits": []}}))
    with pytest.raises(ConnectorError, match="all shards"):
        es().fetch(make_query())


@respx.mock
def test_basic_auth_and_test_connection():
    respx.get(f"{URL}/").mock(return_value=httpx.Response(200, json={"version": {"number": "8.17.4"}}))
    count = respx.get(url__regex=rf"{URL}/logs-(\*|%2A)/_count.*").mock(
        return_value=httpx.Response(200, json={"count": 42}))
    status = es(api_key=None, username="elastic", password=SECRET).test_connection()
    assert status.ok and status.version == "8.17.4" and "matches 42 documents" in status.detail
    assert count.calls.last.request.headers["Authorization"].startswith("Basic ")
    assert count.calls.last.request.method == "GET"
    count.mock(return_value=httpx.Response(200, json={"count": 0}))
    assert "matches no documents" in es().test_connection().detail
    respx.get(f"{URL}/").mock(return_value=httpx.Response(401))
    status = es().test_connection()
    assert not status.ok and "401" in status.detail


@respx.mock
def test_test_connection_without_cluster_privilege():
    respx.get(f"{URL}/").mock(return_value=httpx.Response(403, json={"error": {"type": "security_exception"}}))
    respx.get(url__regex=rf"{URL}/logs-(\*|%2A)/_count.*").mock(return_value=httpx.Response(200, json={"count": 3}))
    assert es().test_connection().ok


def test_opensearch_type():
    src = build_source({"type": "opensearch", "url": URL, "name": "os"})
    assert isinstance(src, OpenSearchSource) and isinstance(src, ElasticsearchSource)
    assert src.type == "opensearch" and es().type == "elasticsearch"


def test_render_query_and_describe():
    src = es()
    text = src.render_query(src.clamp(make_query(levels=["WARN"], max_rows=10)))
    assert text.startswith("POST /logs-*/_search?ignore_unavailable=true")
    body = json.loads(text.split("\n", 1)[1])
    assert body == src.build_body(src.clamp(make_query(levels=["WARN"], max_rows=10)))
    assert SECRET not in text and SECRET not in json.dumps(src.describe())


def test_session_only_posts_to_search():
    src = es()
    with pytest.raises(ConnectorError, match="read-only"):
        src.http.request("POST", "/logs-x/_delete_by_query")
    with pytest.raises(ConnectorError, match="read-only"):
        src.http.request("POST", "/logs-x/_doc")
    with pytest.raises(ConnectorError, match="read-only"):
        src.http.request("DELETE", "/logs-x")
