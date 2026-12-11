from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
import respx

from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.connectors.servicenow import (
    ServiceNowEventSource, ServiceNowProvider, criticality, html_to_markdown, make_timezone,
)
from error_log_analyzer.demo import seed_servicenow
from error_log_analyzer.knowledge.local import parse_kb_markdown
from error_log_analyzer.knowledge.registry import build_provider

from .conftest import FIXTURES, SECRET, make_query

INSTANCE = "https://dev99999.service-now.com"
TABLE = f"{INSTANCE}/api/now/table"


def provider(**cfg) -> ServiceNowProvider:
    base = {"name": "snow", "type": "servicenow", "instance": "dev99999", "username": "integration",
            "password": SECRET}
    base.update(cfg)
    return build_provider(base)


def events_source(**cfg) -> ServiceNowEventSource:
    base = {"name": "snow-events", "type": "servicenow", "instance": INSTANCE, "token": SECRET}
    base.update(cfg)
    return build_source(base)


def fx(name: str):
    return json.loads((FIXTURES / name).read_text())


# -- helpers --------------------------------------------------------------------


def test_instance_shorthand_and_timezones():
    assert provider().client.instance == INSTANCE
    assert make_timezone("UTC") is timezone.utc
    assert make_timezone("+05:30").utcoffset(None).total_seconds() == 19800
    assert make_timezone("Europe/Berlin") is not None
    with pytest.raises(ConnectorError, match="unknown timezone"):
        make_timezone("Mars/Olympus")


def test_criticality():
    assert criticality("1 - most critical") == 1
    assert criticality("4 - not critical") == 4
    assert criticality("") == 3 and criticality("high") == 1


def test_html_to_markdown_headings_lists_and_pseudo_headings():
    md = html_to_markdown("<h3>Symptoms</h3><p>A &amp; B</p><ol><li>one</li><li>two</li></ol>"
                          "<p><strong>Resolution</strong></p><ul><li>fix it</li></ul><script>x()</script>")
    assert "## Symptoms" in md and "A & B" in md and "1. one" in md and "2. two" in md
    assert "## Resolution" in md and "- fix it" in md and "x()" not in md


# -- provider ---------------------------------------------------------------------


@respx.mock
def test_articles():
    route = respx.get(f"{TABLE}/kb_knowledge").mock(return_value=httpx.Response(200, json=fx("servicenow_kb.json")))
    arts = provider(serves=["kb"]).articles()
    req = route.calls.last.request
    assert req.method == "GET" and req.headers["Authorization"].startswith("Basic ")
    p = req.url.params
    assert p["sysparm_query"].startswith("workflow_state=published")
    assert p["sysparm_display_value"] == "true" and p["sysparm_exclude_reference_link"] == "true"
    assert p["sysparm_offset"] == "0" and int(p["sysparm_limit"]) > 0
    assert set(p["sysparm_fields"].split(",")) >= {"number", "short_description", "text", "kb_category", "meta"}
    a, b = arts
    assert a.id == "KB0010001" and a.title == "HikariCP connection pool exhaustion"
    assert a.category == "Resource" and a.apps == ["payments-api"] and "database" in a.tags and "KB-0213" in a.tags
    assert a.signatures == ["Connection is not available, request timed out", "HikariPool"]
    assert "Connection is not available" in a.symptoms and "Pool too small" in a.cause
    assert a.diagnostic_steps == ["Check pool metrics (active/idle/waiting).", "Look for long transactions."]
    assert a.resolution_steps[0].startswith("[change] Increase maximumPoolSize")
    assert a.verification.startswith("No pool timeouts")
    assert a.url == f"{INSTANCE}/kb_view.do?sysparm_article=KB0010001" and a.source == "snow"
    assert b.category == "Network / timeout" and b.signatures == ["503", "upstream"]
    assert "Callers see 503" in b.symptoms and b.resolution_steps == ["Scale out payments-api."]


@respx.mock
def test_paging_uses_offset():
    rows = fx("servicenow_kb.json")["result"]
    route = respx.get(f"{TABLE}/kb_knowledge").mock(side_effect=[
        httpx.Response(200, json={"result": rows[:1]}), httpx.Response(200, json={"result": rows[1:]}),
        httpx.Response(200, json={"result": []})])
    arts = provider(serves=["kb"], page_size=1).articles()
    assert [a.id for a in arts] == ["KB0010001", "KB0010002"]
    assert [c.request.url.params["sysparm_offset"] for c in route.calls] == ["0", "1", "2"]


@respx.mock
def test_incidents_with_timezone_and_category_map():
    route = respx.get(f"{TABLE}/incident").mock(return_value=httpx.Response(200, json=fx("servicenow_incidents.json")))
    incs = provider(serves=["incidents"], timezone="+02:00", category_map={"Network": "Dependency / third-party API"},
                    incident_days=30).incidents()
    q = route.calls.last.request.url.params["sysparm_query"]
    assert q.startswith("stateIN6,7^resolved_at>=javascript:gs.daysAgoStart(30)") and "ORDERBYDESCresolved_at" in q
    a, b = incs
    assert a.id == "INC0010042" and a.service == "payments-api" and a.category == "Resource"
    assert a.error_signature == "Connection is not available, request timed out"
    assert a.resolution.startswith("Raised maximumPoolSize")
    assert a.opened_at == datetime(2026, 8, 14, 8, 12, tzinfo=timezone.utc)
    assert a.minutes_to_resolve == pytest.approx(50.5)
    assert a.kb_refs == ["KB0010001"] and a.url.endswith("number=INC0010042")
    assert b.service == "Orders" and b.category == "Dependency / third-party API" and b.kb_refs == ["KB-0214"]


@respx.mock
def test_apps_and_relations():
    respx.get(f"{TABLE}/cmdb_ci_appl").mock(return_value=httpx.Response(200, json={"result": [
        {"name": "payments-api", "owned_by": "Jane Doe", "support_group": "Payments SRE",
         "business_criticality": "1 - most critical"},
        {"name": "orders-api", "owned_by": "John Roe", "support_group": "", "business_criticality": "3 - less critical"},
    ]}))
    respx.get(f"{TABLE}/cmdb_rel_ci").mock(return_value=httpx.Response(200, json={"result": [
        {"parent": "orders-api", "child": "payments-api", "type": "Depends on::Used by"}]}))
    apps = {a.service: a for a in provider(serves=["cmdb"], cmdb_relations=True).apps()}
    assert apps["payments-api"].criticality == 1 and apps["payments-api"].owner_team == "Payments SRE"
    assert apps["orders-api"].owner_team == "John Roe" and apps["orders-api"].criticality == 3
    assert apps["orders-api"].downstream == ["payments-api"] and apps["payments-api"].upstream == ["orders-api"]


@respx.mock
def test_deployments():
    route = respx.get(f"{TABLE}/change_request").mock(return_value=httpx.Response(200, json={"result": [
        {"number": "CHG0030001", "short_description": "Deploy payments-api 2.3.0 -> 2.3.1 to prod",
         "cmdb_ci": "payments-api", "end_date": "2026-12-11 09:30:00", "work_end": "", "closed_at": ""},
        {"number": "CHG0030002", "short_description": "Patch OS on db hosts", "cmdb_ci": "db-1",
         "end_date": "2026-12-11 09:00:00"},
        {"number": "CHG0030003", "short_description": "Release orders-api v1.8.0", "cmdb_ci": "orders-api",
         "work_end": "2026-12-01 09:00:00"},
    ]}))
    since = datetime(2026, 12, 10, tzinfo=timezone.utc)
    deps = provider(serves=["changes"]).deployments(since=since)
    q = route.calls.last.request.url.params["sysparm_query"]
    assert q.startswith("stateIN0,3^end_date>=javascript:gs.dateGenerate('2026-12-10','00:00:00')")
    assert len(deps) == 1
    d = deps[0]
    assert (d.service, d.version, d.previous_version, d.env, d.change_id) == (
        "payments-api", "2.3.1", "2.3.0", "prod", "CHG0030001")
    assert d.time == datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)


@respx.mock
def test_errors_are_recorded_or_raised():
    respx.get(f"{TABLE}/kb_knowledge").mock(return_value=httpx.Response(401, json={"error": {"message": "User Not Authenticated"}}))
    p = provider(serves=["kb"])
    assert p.articles() == []
    assert p.last_error == "kb: ServiceNow returned 401: check username/password or OAuth token"
    with pytest.raises(ConnectorError):
        provider(serves=["kb"], raise_errors=True).articles()
    respx.get(f"{TABLE}/kb_knowledge").mock(return_value=httpx.Response(403, json={"error": {"message": "ACL"}}))
    with pytest.raises(ConnectorError, match="403"):
        provider(serves=["kb"], raise_errors=True).articles()


@respx.mock
def test_provider_test_connection_and_get_only():
    routes = {t: respx.get(f"{TABLE}/{t}").mock(return_value=httpx.Response(200, json={"result": []}))
              for t in ("kb_knowledge", "incident", "cmdb_ci_appl", "change_request")}
    status = provider().test_connection()
    assert status.ok and "kb_knowledge" in status.detail
    assert all(r.calls.last.request.method == "GET" for r in routes.values())
    assert all(r.calls.last.request.url.params["sysparm_limit"] == "1" for r in routes.values())
    routes["incident"].mock(return_value=httpx.Response(403, json={"error": {"message": "no"}}))
    status = provider().test_connection()
    assert not status.ok and "incident" in status.detail
    with pytest.raises(ConnectorError, match="read-only"):
        provider().client.http.request("POST", "/api/now/table/incident")


def test_unknown_serves():
    with pytest.raises(ConnectorError):
        provider(serves=["kb", "problems"])


# -- event source -----------------------------------------------------------------


@respx.mock
def test_events_query_and_parsing():
    route = respx.get(f"{TABLE}/em_event").mock(return_value=httpx.Response(200, json=fx("servicenow_events.json")))
    src = events_source(timezone="UTC")
    events = src.fetch(make_query(levels=["ERROR", "FATAL"], max_rows=50))
    req = route.calls.last.request
    assert req.method == "GET" and req.headers["Authorization"] == f"Bearer {SECRET}"
    q = req.url.params["sysparm_query"]
    assert q == ("severityIN2,1^time_of_event>=javascript:gs.dateGenerate('2026-12-11','10:00:00')"
                 "^time_of_event<javascript:gs.dateGenerate('2026-12-11','11:00:00')^ORDERBYtime_of_event")
    assert req.url.params["sysparm_limit"] == "50"
    a, b = events
    assert a.level == "FATAL" and a.service == "payments-api" and a.trace_id == "t-100" and a.env == "prod"
    assert a.host == "pay-1" and a.message == "Connection is not available, request timed out"
    assert "Payments.charge" in a.stack_trace and a.attributes["region"] == "eu"
    assert a.attributes["em.source"] == "Dynatrace" and a.source == "snow-events" and a.source_type == "servicenow"
    assert b.level == "WARN" and b.service == "ord-1" and b.attributes["additional_info"] == "not json"


def test_event_service_prefers_the_bound_ci_over_the_node():
    src = ServiceNowEventSource("sn", {"instance": "https://x.service-now.com", "username": "u", "password": "p",
                                       "timezone": "UTC"})
    ev = src.event_from_row({"time_of_event": "2026-12-11 07:01:45", "node": "pg-prod-02", "cmdb_ci": "payments-db",
                             "severity": "Warning", "description": "connections at limit"})
    assert ev.service == "payments-db" and ev.host == "pg-prod-02"


@respx.mock
def test_events_services_filter_and_timezone():
    route = respx.get(f"{TABLE}/em_alert").mock(return_value=httpx.Response(200, json=fx("servicenow_events.json")))
    src = events_source(table="em_alert", time_field="time_of_event", timezone="+01:00")
    events = src.fetch(make_query(services=["payments-api"], text="timed out", trace_ids=["t-100"]))
    q = route.calls.last.request.url.params["sysparm_query"]
    assert "additional_infoLIKEpayments-api^ORnodeINpayments-api^ORcmdb_ci.nameINpayments-api" in q
    assert "descriptionLIKEtimed out^ORmessage_keyLIKEtimed out" in q and "additional_infoLIKEt-100" in q
    assert "gs.dateGenerate('2026-12-11','11:00:00')" in q  # 10:00Z in +01:00
    # 10:01 local (+01:00) is 09:01Z: outside the window, dropped by the safety net
    assert events == []


def test_events_native_guard():
    src = events_source()
    assert src.build_query(make_query(native="source=Dynatrace^severity=1")).startswith("source=Dynatrace^severity=1^time")
    for bad in ("source=x^NQseverity=1", "sys_created_on>javascript:gs.beginningOfYear()", "ORDERBYnumber"):
        with pytest.raises(ConnectorError):
            src.build_query(make_query(native=bad))


def test_events_render_query_and_describe():
    src = events_source()
    text = src.render_query(src.clamp(make_query(levels=["ERROR"], max_rows=5)))
    assert text.startswith("GET /api/now/table/em_event?sysparm_query=severityIN2^time_of_event>=")
    assert "sysparm_limit=5" in text and SECRET not in text
    assert SECRET not in json.dumps(src.describe())


@respx.mock
def test_events_errors_and_test_connection():
    respx.get(f"{TABLE}/em_event").mock(return_value=httpx.Response(401, json={"error": {"message": "x"}}))
    with pytest.raises(ConnectorError, match="ServiceNow returned 401"):
        events_source().fetch(make_query())
    assert not events_source().test_connection().ok
    respx.get(f"{TABLE}/em_event").mock(return_value=httpx.Response(200, json={"result": []}))
    assert events_source().test_connection().ok
    respx.get(f"{TABLE}/em_event").mock(return_value=httpx.Response(500, text="oops"))
    with pytest.raises(ConnectorError, match="500"):
        events_source().fetch(make_query())


# -- seeder -------------------------------------------------------------------------

KB_MD = """---
id: KB-0213
title: HikariCP connection pool exhaustion
category: Resource
apps: [payments-api]
signatures: ["Connection is not available, request timed out", "HikariPool"]
tags: [database, connection-pool]
---
## Symptoms
Requests fail with `Connection is not available`.

## Cause
The pool is too small for the load.

## Diagnostic steps
1. Check `HikariPool-1 - Pool stats` lines.
2. Look for long transactions
   that hold connections.

## Resolution steps
1. [change] Increase maximumPoolSize through the standard change process.
2. Restart the leaking pod.

## Verification
No pool timeouts for 30 minutes.
"""


def test_seed_markdown_round_trips_through_the_connector():
    local = parse_kb_markdown(KB_MD)
    row = {"number": "KB0010001", "short_description": local.title, "text": seed_servicenow.article_body_html(local),
           "meta": seed_servicenow.kb_meta(local), "kb_category": ""}
    remote = provider(serves=["kb"]).article_from_row(row)
    assert remote.diagnostic_steps == local.diagnostic_steps
    assert remote.resolution_steps == local.resolution_steps
    assert remote.signatures == local.signatures and remote.apps == local.apps
    assert remote.category == local.category and set(local.tags) <= set(remote.tags)
    assert remote.cause == local.cause and remote.verification == local.verification


def _write_demo_data(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-0213.md").write_text(KB_MD, encoding="utf-8")
    (tmp_path / "incidents.json").write_text(json.dumps([{
        "id": "INC-1", "title": "Pool timeouts", "description": "Checkout failing", "resolution": "Raised pool size",
        "category": "Resource", "service": "payments-api", "error_signature": "Connection is not available",
        "opened_at": "2026-08-14T10:00:00Z", "resolved_at": "2026-08-14T11:00:00Z", "kb_refs": ["KB-0213"]}]))
    return ["--kb-dir", str(kb), "--incidents", str(tmp_path / "incidents.json")]


def test_seed_dry_run_makes_no_requests(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SN_USERNAME", "admin")
    monkeypatch.setenv("SN_PASSWORD", SECRET)
    with respx.mock(assert_all_called=False) as router:
        any_call = router.route().mock(return_value=httpx.Response(500))
        assert seed_servicenow.main(["--instance", INSTANCE, *_write_demo_data(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "KB-0213: HikariCP connection pool exhaustion" in out and "Dry run" in out and SECRET not in out
    assert not any_call.called


def test_seed_refuses_non_pdi(tmp_path):
    with pytest.raises(SystemExit):
        seed_servicenow.main(["--instance", "https://acme.service-now.com", "--yes"])


@respx.mock
def test_seed_with_yes_creates_records(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SN_USERNAME", "admin")
    monkeypatch.setenv("SN_PASSWORD", SECRET)
    respx.get(f"{TABLE}/kb_knowledge_base").mock(return_value=httpx.Response(200, json={"result": [{"sys_id": "kbb1"}]}))
    respx.get(f"{TABLE}/kb_knowledge").mock(return_value=httpx.Response(200, json={"result": []}))
    respx.get(f"{TABLE}/cmdb_ci_appl").mock(return_value=httpx.Response(200, json={"result": []}))
    respx.get(f"{TABLE}/incident").mock(return_value=httpx.Response(200, json={"result": []}))
    kb_post = respx.post(f"{TABLE}/kb_knowledge").mock(return_value=httpx.Response(
        201, json={"result": {"sys_id": "k1", "number": "KB0010001"}}))
    ci_post = respx.post(f"{TABLE}/cmdb_ci_appl").mock(return_value=httpx.Response(201, json={"result": {"sys_id": "ci1"}}))
    inc_post = respx.post(f"{TABLE}/incident").mock(return_value=httpx.Response(
        201, json={"result": {"sys_id": "i1", "number": "INC0010001"}}))
    assert seed_servicenow.main(["--instance", INSTANCE, "--yes", *_write_demo_data(tmp_path)]) == 0
    kb_body = json.loads(kb_post.calls.last.request.content)
    assert kb_body["workflow_state"] == "published" and kb_body["kb_knowledge_base"] == "kbb1"
    assert "<h2>Symptoms</h2>" in kb_body["text"] and "app:payments-api" in kb_body["meta"]
    assert json.loads(ci_post.calls.last.request.content) == {"name": "payments-api"}
    inc = json.loads(inc_post.calls.last.request.content)
    assert inc["state"] == "6" and inc["cmdb_ci"] == "ci1" and inc["opened_at"] == "2026-08-14 10:00:00"
    assert "Service: payments-api" in inc["description"] and "Error signature:" in inc["description"]
    assert "KB0010001 (KB-0213)" in inc["close_notes"]
    assert "Created 1 KB articles, 1 applications, 1 incidents" in capsys.readouterr().out
