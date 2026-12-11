from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from error_log_analyzer.connectors._common import epoch_s
from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.connectors.splunk import DENIED_COMMANDS, validate_spl

from .conftest import FIXTURES, SECRET, T0, T1, make_query

URL = "https://splunk.test:8089"
V2 = f"{URL}/services/search/v2/jobs/export"
V1 = f"{URL}/services/search/jobs/export"


def splunk(**cfg):
    base = {"name": "splunk-test", "type": "splunk", "url": URL, "token": SECRET, "index": "app_logs"}
    base.update(cfg)
    return build_source(base)


def export_body() -> bytes:
    return (FIXTURES / "splunk_export.jsonl").read_bytes()


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def test_build_spl_from_filters():
    src = splunk(index=["app_logs", "web"], sourcetypes=["log4j"])
    spl = src.build_spl(src.clamp(make_query(services=["payments-api"], levels=["error", "fatal"],
                                             text='pool "timed out"', trace_ids=["t-1", "t-2"], max_rows=50)))
    assert spl.startswith('search (index="app_logs" OR index="web") sourcetype="log4j" ')
    assert '(service="payments-api" OR source="*payments-api*" OR "payments-api")' in spl
    assert "(ERROR OR SEVERE OR FATAL OR CRITICAL OR CRIT OR EMERG OR ALERT OR PANIC)" in spl
    assert '"pool \\"timed out\\""' in spl
    assert '("t-1" OR "t-2")' in spl
    assert " | head 50 | fields _time _raw host source sourcetype index service" in spl


def test_custom_service_and_level_fields():
    src = splunk(service_field="app.name", level_field="log_level")
    spl = src.build_spl(make_query(services=["orders"], levels=["WARN"]))
    assert 'app.name="orders"' in spl
    assert 'log_level IN ("warn", "warning")' in spl
    with pytest.raises(ConnectorError):
        splunk(service_field='x" | delete')


@respx.mock
def test_fetch_request_and_parsing():
    route = respx.post(V2).mock(return_value=httpx.Response(200, content=export_body()))
    src = splunk()
    events = src.fetch(make_query(services=["payments-api"], max_rows=50))
    req = route.calls.last.request
    assert req.method == "POST"
    assert req.headers["Authorization"] == f"Bearer {SECRET}"
    assert req.headers["User-Agent"] == "tcs-error-log-analyzer/0.1"
    data = form(req)
    assert data["output_mode"] == "json"
    assert data["earliest_time"] == epoch_s(T0) and data["latest_time"] == epoch_s(T1)
    assert data["search"].endswith("| head 50 | fields _time _raw host source sourcetype index service")
    assert "%6N" in data["output_time_format"]

    assert len(events) == 3  # preview row and messages ignored
    first, second, third = events
    assert [e.timestamp for e in events] == sorted(e.timestamp for e in events)
    assert first.level == "ERROR" and first.service == "payments-api" and first.trace_id == "t-100"
    assert "HikariPool.getConnection" in first.stack_trace
    assert first.timestamp.isoformat() == "2026-12-11T10:01:00.250000+00:00"
    assert first.attributes["splunk.index"] == "app_logs"
    assert first.attributes["splunk.sourcetype"] == "log4j"
    assert first.source == "splunk-test" and first.source_type == "splunk"
    assert second.level == "WARN" and second.service == "payments-api"  # from source file name
    assert second.host == "pay-2"
    assert third.timestamp.isoformat() == "2026-12-11T10:03:30+00:00"  # "... GMT" format
    assert third.host == "web-1"


@respx.mock
def test_max_rows_is_capped_by_config():
    route = respx.post(V2).mock(return_value=httpx.Response(200, content=export_body()))
    src = splunk(max_rows=2)
    events = src.fetch(make_query(max_rows=10_000))
    assert form(route.calls.last.request)["search"].count("| head 2 ") == 1
    assert len(events) == 2


@respx.mock
def test_window_is_clamped_to_max_window_hours():
    route = respx.post(V2).mock(return_value=httpx.Response(200, content=b""))
    src = splunk(max_window_hours=1)
    from datetime import timedelta
    src.fetch(make_query(start=T1 - timedelta(days=3), end=T1))
    assert form(route.calls.last.request)["earliest_time"] == epoch_s(T0)


@respx.mock
def test_level_post_filter_drops_term_false_positives():
    body = json.dumps({"preview": False, "result": {
        "_raw": "2026-12-11 10:00:01,000 INFO payments-api 2.3.1 prod web - error_rate=0 nothing wrong",
        "_time": "2026-12-11T10:00:01.000000+00:00", "service": "payments-api"}}).encode()
    respx.post(V2).mock(return_value=httpx.Response(200, content=body))
    assert splunk().fetch(make_query(levels=["ERROR"])) == []


@respx.mock
def test_v2_404_falls_back_to_v1_and_is_remembered():
    v2 = respx.post(V2).mock(return_value=httpx.Response(404, text="<response/>"))
    v1 = respx.post(V1).mock(return_value=httpx.Response(200, content=export_body()))
    src = splunk()
    assert len(src.fetch(make_query())) == 3
    assert len(src.fetch(make_query())) == 3
    assert v2.call_count == 1 and v1.call_count == 2


@respx.mock
def test_basic_auth():
    route = respx.post(V2).mock(return_value=httpx.Response(200, content=b""))
    src = splunk(token=None, username="svc_logs", password=SECRET)
    src.fetch(make_query())
    assert route.calls.last.request.headers["Authorization"].startswith("Basic ")


@respx.mock
def test_401_message_is_short_and_secret_free(caplog):
    respx.post(V2).mock(return_value=httpx.Response(
        401, json={"messages": [{"type": "ERROR", "text": f"Unauthorized {SECRET}"}]}))
    src = splunk()
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ConnectorError) as err:
        src.fetch(make_query())
    assert str(err.value) == "Splunk returned 401: check token or username/password"
    assert SECRET not in caplog.text


@respx.mock
def test_500_and_search_errors():
    respx.post(V2).mock(return_value=httpx.Response(500, text="internal error"))
    with pytest.raises(ConnectorError, match="Splunk returned 500: server error"):
        splunk().fetch(make_query())
    respx.post(V2).mock(return_value=httpx.Response(
        400, json={"messages": [{"type": "FATAL", "text": "Unknown search command 'nosuch'."}]}))
    with pytest.raises(ConnectorError, match="Unknown search command"):
        splunk().fetch(make_query(native="index=main | nosuch"))
    respx.post(V2).mock(return_value=httpx.Response(
        200, content=b'{"messages":[{"type":"FATAL","text":"Error in search"}]}\n'))
    with pytest.raises(ConnectorError, match="Splunk search failed: Error in search"):
        splunk().fetch(make_query())


def test_unreachable_and_timeout():
    with respx.mock:
        respx.post(V2).mock(side_effect=httpx.ConnectError("connection refused"))
        with pytest.raises(ConnectorError, match="Splunk is unreachable at https://splunk.test:8089"):
            splunk().fetch(make_query())
    with respx.mock:
        respx.post(V2).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(ConnectorError, match="Splunk timed out after 7s"):
            splunk(timeout_seconds=7).fetch(make_query())


@pytest.mark.parametrize("spl", [
    "index=main | collect index=summary",
    "index=main | outputlookup bad.csv",
    "index=main | outputcsv x",
    "index=main | outputtext",
    "search index=main | delete",
    "| makeresults | sendemail to=a@example.com",
    "| makeresults | sendalert my_action",
    "index=main | tscollect namespace=x",
    "| mcollect index=metrics",
    "| meventcollect index=metrics",
    "| run myscript",
    "| script python myscript",
    'index=main | map search="search index=main | delete"',
    "| savedsearch my_report",
    "| rest /services/saved/searches method=POST",
    "index=main [| outputcsv sub.csv]",
    "index=main |delete",
    "index=main |   COLLECT index=x",
    "| dump basefilename=x",
    "index=main `my_macro`",
    "index=main earliest=-30d",
    "index=main latest=now",
    'index=main | search "x" | sendalert foo',
    "delete index=main",
])
def test_denied_spl(spl):
    with pytest.raises(ConnectorError, match="refused"):
        validate_spl(spl)


@pytest.mark.parametrize("spl", [
    "index=main error | stats count by host",
    "| rest /services/server/info",
    "| rest /services/server/info method=get",
    'index=main "connection refused" | table _time host _raw',
    "index=main [search index=main error | head 5 | fields host]",
    "| inputlookup hosts.csv",
])
def test_allowed_spl(spl):
    validate_spl(spl)


def test_extra_denied_commands():
    src = splunk(extra_denied_commands=["jirarest"])
    with pytest.raises(ConnectorError):
        src.build_spl(make_query(native="index=main | jirarest create"))


def test_deny_list_covers_required_commands():
    for cmd in ("collect", "outputlookup", "outputcsv", "outputtext", "delete", "sendemail", "sendalert",
                "tscollect", "mcollect", "meventcollect", "run", "script", "map"):
        assert cmd in DENIED_COMMANDS


@respx.mock
def test_native_spl_passthrough_is_capped():
    route = respx.post(V2).mock(return_value=httpx.Response(200, content=export_body()))
    src = splunk()
    src.fetch(make_query(native="index=app_logs ERROR | where linecount>1", max_rows=25))
    assert form(route.calls.last.request)["search"] == "search index=app_logs ERROR | where linecount>1 | head 25"
    src.fetch(make_query(native="| tstats count where index=main by host"))
    assert form(route.calls.last.request)["search"].startswith("| tstats count")
    with pytest.raises(ConnectorError):
        splunk(allow_native=False).fetch(make_query(native="index=main"))


@respx.mock
def test_test_connection():
    respx.get(f"{URL}/services/server/info").mock(return_value=httpx.Response(
        200, json={"entry": [{"content": {"version": "9.4.2", "serverName": "sh1"}}]}))
    status = splunk().test_connection()
    assert status.ok and status.version == "9.4.2" and "sh1" in status.detail
    respx.get(f"{URL}/services/server/info").mock(return_value=httpx.Response(401, json={}))
    status = splunk().test_connection()
    assert not status.ok and "401" in status.detail and SECRET not in status.detail


def test_describe_and_render_query_hide_secrets():
    src = splunk(password=SECRET, username="u")
    text = json.dumps(src.describe())
    assert SECRET not in text and "********" in text
    rendered = src.render_query(src.clamp(make_query(services=["payments-api"], levels=["ERROR"], max_rows=10)))
    assert rendered.startswith('search index="app_logs" ')
    assert "| head 10" in rendered and "2026-12-11T10:00:00.000Z" in rendered
    assert SECRET not in rendered


def test_session_refuses_writes():
    src = splunk()
    for method, path in (("DELETE", "/services/search/jobs/x"), ("POST", "/services/saved/searches"),
                         ("PUT", "/services/x")):
        with pytest.raises(ConnectorError, match="read-only"):
            src.http.request(method, path)


def test_tls_options(tmp_path):
    from error_log_analyzer.connectors._http import tls_verify
    assert tls_verify({"verify_tls": False}) is False
    assert tls_verify({}) is True
    with pytest.raises(ConnectorError, match="TLS setup failed"):
        tls_verify({"ca_bundle": str(tmp_path / "missing.pem")})
    assert splunk(verify_tls=False).http.client is not None
