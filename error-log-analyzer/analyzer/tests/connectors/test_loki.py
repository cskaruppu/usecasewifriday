from __future__ import annotations

import json

import httpx
import pytest
import respx

from error_log_analyzer.connectors._common import epoch_ns
from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.registry import build_source

from .conftest import FIXTURES, SECRET, T0, T1, make_query

URL = "http://loki.test:3100"
QR = f"{URL}/loki/api/v1/query_range"


def loki(**cfg):
    base = {"name": "loki-test", "type": "loki", "url": URL}
    base.update(cfg)
    return build_source(base)


def fixture_json():
    return json.loads((FIXTURES / "loki_query_range.json").read_text())


def test_logql_building():
    src = loki()
    assert src.build_logql(make_query()) == '{service_name=~".+"}'
    assert src.build_logql(make_query(services=["payments-api"])) == '{service_name="payments-api"}'
    q = src.build_logql(make_query(services=["a.b", "c"], levels=["ERROR", "warn"], text="took 2.5s (p99)",
                                   trace_ids=["t-1", "t+2"]))
    assert q.startswith(r'{service_name=~"a\\.b|c"}')
    assert r"|~ `(?i)\b(warn|warning|error|severe)\b`" in q
    assert r"|~ `(?i)took 2\.5s \(p99\)`" in q
    assert r"|~ `t-1|t\+2`" in q
    with_sel = loki(selector='{namespace="prod", cluster="eu"}', service_label="app")
    assert with_sel.build_logql(make_query(services=["x"])) == '{namespace="prod", cluster="eu", app="x"}'
    assert with_sel.build_logql(make_query()) == '{namespace="prod", cluster="eu"}'
    assert '"`"' not in src.build_logql(make_query(text="a`b"))
    assert 'a`b' in src.build_logql(make_query(text="a`b"))


def test_invalid_config():
    with pytest.raises(ConnectorError):
        loki(service_label="bad label")
    with pytest.raises(ConnectorError):
        loki(selector="namespace=prod")


@respx.mock
def test_request_and_parsing():
    route = respx.get(QR).mock(return_value=httpx.Response(200, json=fixture_json()))
    src = loki(tenant="team-a", username="loki", password=SECRET)
    events = src.fetch(make_query(max_rows=100))
    req = route.calls.last.request
    assert req.method == "GET"
    assert req.headers["X-Scope-OrgID"] == "team-a"
    assert req.headers["Authorization"].startswith("Basic ")
    p = req.url.params
    assert p["start"] == str(epoch_ns(T0)) and p["end"] == str(epoch_ns(T1))
    assert p["limit"] == "100" and p["direction"] == "forward"
    assert len(events) == 3
    a, b, c = events
    assert a.level == "ERROR" and a.service == "payments-api" and a.env == "prod" and a.trace_id == "t-100"
    assert a.timestamp.isoformat() == "2026-12-11T10:01:00.250000+00:00"
    assert a.attributes["loki.stream"]["host"] == "pay-1"
    assert b.level == "WARN" and b.service == "payments-api" and b.message == "Slow query 2300 ms"
    assert b.attributes["loki.metadata"] == {"trace_id": "t-101"}
    assert c.level == "ERROR" and c.service == "orders-api" and c.trace_id == "t-200"
    assert all(e.source == "loki-test" and e.source_type == "loki" for e in events)


@respx.mock
def test_bearer_token_and_limit_cap():
    route = respx.get(QR).mock(return_value=httpx.Response(200, json={"data": {"resultType": "streams", "result": []}}))
    loki(token=SECRET, max_rows=7).fetch(make_query(max_rows=500))
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {SECRET}"
    assert route.calls.last.request.url.params["limit"] == "7"


@respx.mock
def test_paging_with_boundary_dedupe():
    base = epoch_ns(T0)
    page1 = {"data": {"resultType": "streams", "result": [{"stream": {"service_name": "s"}, "values": [
        [str(base + 1_000_000_000), "INFO one"], [str(base + 2_000_000_000), "INFO two"]]}]}}
    page2 = {"data": {"resultType": "streams", "result": [{"stream": {"service_name": "s"}, "values": [
        [str(base + 2_000_000_000), "INFO two"], [str(base + 3_000_000_000), "INFO three"],
        [str(base + 4_000_000_000), "INFO four"]]}]}}
    route = respx.get(QR).mock(side_effect=[httpx.Response(200, json=page1), httpx.Response(200, json=page2)])
    events = loki(page_size=2).fetch(make_query(max_rows=3))
    assert [e.message.split()[-1] for e in events] == ["one", "two", "three"]
    assert route.call_count == 2
    assert route.calls[1].request.url.params["start"] == str(base + 2_000_000_000)


@respx.mock
def test_native_logql_and_metric_queries():
    route = respx.get(QR).mock(return_value=httpx.Response(200, json=fixture_json()))
    loki().fetch(make_query(native='{job="x"} |= "timeout"'))
    assert route.calls.last.request.url.params["query"] == '{job="x"} |= "timeout"'
    route.mock(return_value=httpx.Response(200, json={"data": {"resultType": "matrix", "result": []}}))
    with pytest.raises(ConnectorError, match="log query"):
        loki().fetch(make_query(native='rate({job="x"}[5m])'))


@respx.mock
def test_errors():
    respx.get(QR).mock(return_value=httpx.Response(401, text="no org id"))
    with pytest.raises(ConnectorError, match="Loki returned 401: check username/password or token"):
        loki().fetch(make_query())
    respx.get(QR).mock(return_value=httpx.Response(400, text="parse error at line 1, col 5: syntax error"))
    with pytest.raises(ConnectorError, match="Loki returned 400: .*syntax error"):
        loki().fetch(make_query())
    respx.get(QR).mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(ConnectorError, match="Loki returned 500"):
        loki().fetch(make_query())


@respx.mock
def test_test_connection():
    respx.get(f"{URL}/ready").mock(return_value=httpx.Response(200, text="ready"))
    respx.get(f"{URL}/loki/api/v1/labels").mock(return_value=httpx.Response(
        200, json={"status": "success", "data": ["service_name", "env"]}))
    respx.get(f"{URL}/loki/api/v1/status/buildinfo").mock(return_value=httpx.Response(200, json={"version": "3.4.2"}))
    status = loki().test_connection()
    assert status.ok and status.version == "3.4.2" and "ready" in status.detail
    respx.get(f"{URL}/loki/api/v1/labels").mock(return_value=httpx.Response(401))
    assert not loki().test_connection().ok


def test_render_query():
    src = loki(password=SECRET, username="u")
    text = src.render_query(src.clamp(make_query(services=["payments-api"], levels=["ERROR"], max_rows=20)))
    assert text.startswith(r'{service_name="payments-api"} |~ `(?i)\b(error|severe)\b`')
    assert "limit=20" in text and "direction=forward" in text and SECRET not in text
