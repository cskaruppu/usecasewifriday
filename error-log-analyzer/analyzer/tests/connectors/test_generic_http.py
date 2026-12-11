from __future__ import annotations

import json

import httpx
import pytest
import respx

from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.registry import build_source

from .conftest import FIXTURES, SECRET, make_query

DD_URL = "https://api.datadoghq.com/api/v2/logs/events/search"


def datadog(**cfg):
    base = {
        "name": "datadog", "type": "http", "method": "POST", "url": DD_URL,
        "headers": {"DD-API-KEY": SECRET, "DD-APPLICATION-KEY": "app-" + SECRET, "Content-Type": "application/json"},
        "body": {"filter": {"from": "{start_iso}", "to": "{end_iso}", "query": "{query}"},
                 "sort": "timestamp", "page": {"limit": "{max_rows}"}},
        "default_query": "env:prod",
        "query_parts": {"services": "service:({values})", "levels": "status:({values})",
                        "level_values": {"FATAL": ["critical", "emergency"]}, "text": '"{value}"'},
        "results_path": "data",
        "field_map": {"timestamp": "attributes.timestamp", "message": "attributes.message",
                      "service": "attributes.service", "level": "attributes.status", "host": "attributes.host",
                      "trace_id": "attributes.attributes.trace_id"},
        "next_page_path": "meta.page.after", "page_param": "page.cursor",
    }
    base.update(cfg)
    return build_source(base)


def page(name):
    return json.loads((FIXTURES / name).read_text())


@respx.mock
def test_datadog_style_post_with_templating_mapping_and_paging():
    route = respx.post(DD_URL).mock(side_effect=[httpx.Response(200, json=page("datadog_page1.json")),
                                                 httpx.Response(200, json=page("datadog_page2.json"))])
    events = datadog().fetch(make_query(services=["payments-api", "orders-api"], levels=["ERROR", "WARN", "FATAL"],
                                        max_rows=100))
    first = route.calls[0].request
    assert first.method == "POST" and first.headers["DD-API-KEY"] == SECRET
    body = json.loads(first.content)
    assert body["filter"] == {"from": "2026-12-11T10:00:00.000Z", "to": "2026-12-11T11:00:00.000Z",
                              "query": "env:prod service:(payments-api OR orders-api) "
                                       "status:(warn OR error OR critical OR emergency)"}
    assert body["page"] == {"limit": 100}  # whole-string placeholder keeps the int type
    assert json.loads(route.calls[1].request.content)["page"] == {"limit": 100, "cursor": "cursor-2"}
    assert [e.message for e in events] == ["Connection is not available, request timed out", "Slow query 2300 ms",
                                           "Upstream payments-api returned 503"]  # 12:00 item is outside the window
    a = events[0]
    assert a.level == "ERROR" and a.service == "payments-api" and a.host == "pay-1" and a.trace_id == "t-100"
    assert a.attributes["id"] == "AAA" and "attributes.message" not in a.attributes
    assert a.source == "datadog" and a.source_type == "http"


@respx.mock
def test_client_side_filters_and_max_rows():
    respx.post(DD_URL).mock(side_effect=[httpx.Response(200, json=page("datadog_page1.json")),
                                         httpx.Response(200, json=page("datadog_page2.json"))])
    events = datadog(max_rows=1).fetch(make_query(levels=["ERROR"]))
    assert len(events) == 1 and events[0].level == "ERROR"


@respx.mock
def test_native_query_and_get_with_params_and_line_field():
    url = "https://logs.example.com/api/search"
    route = respx.get(url).mock(return_value=httpx.Response(200, json={"hits": [
        {"line": "2026-12-11 10:05:00,000 ERROR billing 1.0.0 prod [trace_id=x-1] pay - card declined",
         "ts": 1796983500000, "app": "billing-fallback"},
        {"line": "plain text without timestamp", "ts": 1796983560000, "app": "billing"},
    ], "next": None}))
    src = build_source({"name": "custom", "type": "http", "url": url, "auth": {"type": "bearer", "token": SECRET},
                        "params": {"q": "{query}", "from": "{start_ms}", "to": "{end_ms}", "size": "{max_rows}",
                                   "ns": "{start_ns}", "s": "{start_epoch}"},
                        "results_path": "hits", "line_field": "line",
                        "field_map": {"timestamp": "ts", "service": "app"}})
    events = src.fetch(make_query(native="app:billing AND error", max_rows=10))
    req = route.calls.last.request
    assert req.method == "GET" and req.headers["Authorization"] == f"Bearer {SECRET}"
    assert req.url.params["q"] == "app:billing AND error"
    assert req.url.params["from"] == "1796983200000" and req.url.params["size"] == "10"
    assert req.url.params["s"] == "1796983200" and req.url.params["ns"] == "1796983200000000000"
    first, second = events
    assert first.service == "billing" and first.level == "ERROR" and first.trace_id == "x-1"  # parsed line wins
    assert first.timestamp.isoformat() == "2026-12-11T10:05:00+00:00"
    assert second.service == "billing" and second.timestamp.isoformat() == "2026-12-11T10:06:00+00:00"


@respx.mock
def test_auth_variants():
    url = "https://logs.example.com/search"
    route = respx.get(url).mock(return_value=httpx.Response(200, json=[]))
    build_source({"type": "http", "url": url, "auth": {"type": "basic", "username": "u", "password": SECRET}}
                 ).fetch(make_query())
    assert route.calls.last.request.headers["Authorization"].startswith("Basic ")
    build_source({"type": "http", "url": url, "auth": {"type": "header", "header_name": "X-Api-Key", "token": SECRET}}
                 ).fetch(make_query())
    assert route.calls.last.request.headers["X-Api-Key"] == SECRET
    build_source({"type": "http", "url": url, "auth": {"type": "header", "header_name": "Authorization",
                                                        "prefix": "Api-Token", "token": SECRET}}).fetch(make_query())
    assert route.calls.last.request.headers["Authorization"] == f"Api-Token {SECRET}"
    with pytest.raises(ConnectorError):
        build_source({"type": "http", "url": url, "auth": {"type": "oauth-dance"}})


@respx.mock
def test_next_url_pagination_stays_on_origin():
    url = "https://logs.example.com/v1/logs"
    respx.get(url).mock(return_value=httpx.Response(200, json={
        "items": [{"timestamp": "2026-12-11T10:01:00Z", "level": "error", "message": "a"}],
        "next": "https://evil.example.net/steal"}))
    src = build_source({"type": "http", "url": url, "results_path": "items", "next_page_path": "next",
                        "auth": {"type": "bearer", "token": SECRET}})
    assert len(src.fetch(make_query())) == 1
    assert all(c.request.url.host == "logs.example.com" for c in respx.calls)


def test_only_get_or_post():
    for method in ("PUT", "DELETE", "PATCH"):
        with pytest.raises(ConnectorError, match="GET or POST"):
            build_source({"type": "http", "method": method, "url": "https://x.example.com/a"})
    src = datadog()
    with pytest.raises(ConnectorError, match="read-only"):
        src.http.request("POST", "/api/v2/logs/config/indexes")


@respx.mock
def test_errors_are_short():
    respx.post(DD_URL).mock(return_value=httpx.Response(403, json={"errors": ["Forbidden"]}))
    with pytest.raises(ConnectorError) as err:
        datadog(product="Datadog").fetch(make_query())
    assert str(err.value).startswith("Datadog returned 403: the account is not allowed")
    respx.post(DD_URL).mock(return_value=httpx.Response(401, json={"errors": [f"bad key {SECRET}"]}))
    with pytest.raises(ConnectorError) as err:
        datadog().fetch(make_query())
    assert SECRET not in str(err.value) and "401" in str(err.value)
    respx.post(DD_URL).mock(return_value=httpx.Response(200, text="<html>login</html>"))
    with pytest.raises(ConnectorError, match="non-JSON"):
        datadog().fetch(make_query())


@respx.mock
def test_test_connection():
    respx.post(DD_URL).mock(return_value=httpx.Response(200, json={"data": [], "meta": {}}))
    status = datadog().test_connection()
    assert status.ok and "search answered" in status.detail
    respx.post(DD_URL).mock(return_value=httpx.Response(401))
    assert not datadog().test_connection().ok


def test_render_query_and_describe_hide_secrets():
    src = datadog(params={"api_key": SECRET})
    text = src.render_query(src.clamp(make_query(services=["payments-api"], max_rows=50)))
    assert text.startswith(f"POST {DD_URL}")
    assert '"query": "env:prod service:(payments-api)"' in text and '"limit": 50' in text
    assert SECRET not in text
    d = json.dumps(src.describe())
    assert SECRET not in d and "********" in d
