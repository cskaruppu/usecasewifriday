"""Hand-off to ServiceNow (create incident) and Teams (post a card): content, dedupe, history, safety.

HTTP is faked with respx; nothing reaches the internet.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from error_log_analyzer.api.main import create_app
from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.ops import handoff
from error_log_analyzer.ops.handoff import HUMAN_ONLY

from tests.conftest import demo_lines

SECRET = "sn-pa55word-value-4711"
INSTANCE = "https://dev99999.service-now.com"
TABLE = f"{INSTANCE}/api/now/table/incident"
SYS_ID = "a" * 32
WEBHOOK = ("https://prod-01.westeurope.logic.azure.com:443/workflows/abc123/triggers/manual/paths/invoke"
           "?api-version=2016-06-01&sp=%2Ftriggers&sv=1.0&sig=TopSecretSignature0123456789")
WEBHOOK_ROUTE = "https://prod-01.westeurope.logic.azure.com/workflows/abc123/triggers/manual/paths/invoke"


@pytest.fixture
def api(settings, tmp_path):
    settings.integrations_file = str(tmp_path / "integrations.yaml")
    settings.ui_url = "http://localhost:8501"
    settings.handoff = {
        "servicenow": {"instance": "dev99999", "username": "ela.integration", "password": SECRET,
                       "assignment_group": "Service Desk",
                       "assignment_group_map": {"Payments Platform": "Payments SRE"}, "caller_id": "ela.integration"},
        "teams": {"webhook_url": WEBHOOK},
    }
    app = create_app(settings, start_background=False)
    with TestClient(app) as client:
        yield client


def login(client, user):
    r = client.post("/auth/login", json={"username": user, "password": f"{user}-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def cluster(api):
    up = api.post("/analyze/upload", json={"filename": "p.log", "text": "\n".join(demo_lines(40))},
                  headers=login(api, "engineer"))
    assert up.status_code == 200
    e = api.app.state.engine
    return next(c for c in up.json()["clusters"]
                if e.store.one("SELECT service FROM clusters WHERE cluster_id = ?", (c,))["service"] == "payments-api")


def created(number="INC0010001", sys_id=SYS_ID, state="New", active="true"):
    return httpx.Response(201, json={"result": {"sys_id": sys_id, "number": number, "state": state, "active": active,
                                                "assigned_to": "", "assignment_group": "Payments SRE",
                                                "sys_updated_on": "2026-12-11 13:30:00"}})


# -- content --------------------------------------------------------------------------------


def test_preview_shows_exactly_what_would_be_sent_and_sends_nothing(api, cluster):
    eng = login(api, "engineer")
    with respx.mock(assert_all_called=False) as router:
        anything = router.route().mock(return_value=httpx.Response(500))
        r = api.post(f"/clusters/{cluster}/handoff/preview", headers=eng, json={"target": "servicenow"})
        assert r.status_code == 200, r.text
        assert not anything.called
    p = r.json()
    assert p["configured"] and p["endpoint"] == f"POST {TABLE}" and p["existing"] is None
    title = p["title"]
    assert title.startswith("[P2 High] payments-api: HikariPool-1") and len(title) <= 160
    assert "payments-api: payments-api" not in title
    body = p["payload"]
    assert body["short_description"] == title
    assert (body["impact"], body["urgency"]) == ("1", "2")
    assert body["assignment_group"] == "Payments SRE" and body["caller_id"] == "ela.integration"
    assert body["cmdb_ci"] == "payments-api" and body["category"] == "hardware"
    assert body["correlation_id"] == f"ela:{cluster}"
    assert f"RESOLUTION STEPS — {HUMAN_ONLY}" in body["description"]
    assert "PROBABLE ROOT CAUSE" in body["description"] and "Confidence:  high" in body["description"]
    assert "KB-9001" in body["description"] and "log:" in body["description"]
    assert f"http://localhost:8501/guide?cluster={cluster}" in body["description"]
    assert body["work_notes"].startswith("Hand-off note") and "Suspected:" in body["work_notes"]
    assert len(body["description"]) <= handoff.DESCRIPTION_MAX
    assert "HAND-OFF NOTE" in p["text"] and HUMAN_ONLY in p["text"]
    assert "jane.doe" not in json.dumps(p)  # masked at ingest
    assert SECRET not in r.text
    t = api.post(f"/clusters/{cluster}/handoff/preview", headers=eng, json={"target": "teams"}).json()
    assert t["endpoint"] == "POST Teams webhook on prod-01.westeurope.logic.azure.com"
    assert "TopSecretSignature" not in json.dumps(t) and "abc123" not in json.dumps(t)
    card = t["payload"]["attachments"][0]
    assert card["contentType"] == "application/vnd.microsoft.card.adaptive"
    texts = json.dumps(card["content"], ensure_ascii=False)
    assert card["content"]["type"] == "AdaptiveCard" and HUMAN_ONLY in texts
    assert card["content"]["actions"][0]["url"] == f"http://localhost:8501/guide?cluster={cluster}"


def test_priority_map():
    assert [handoff._priority({}, p) for p in ("P1", "P2", "P3", "P4")] == [(1, 1), (1, 2), (2, 2), (3, 3)]
    assert handoff._priority({"priority_map": {"P4": {"impact": 2, "urgency": 3}}}, "P4") == (2, 3)


# -- ServiceNow -------------------------------------------------------------------------------


@respx.mock
def test_create_ticket_dedupe_force_and_history(api, cluster):
    eng, viewer, admin = login(api, "engineer"), login(api, "viewer"), login(api, "admin")
    post = respx.post(TABLE).mock(return_value=created())
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out == {"target": "servicenow", "result": "created", "created": True, "handoff_id": out["handoff_id"],
                   "number": "INC0010001", "sys_id": SYS_ID, "url": f"{INSTANCE}/incident.do?sys_id={SYS_ID}",
                   "state": "New"}
    req = post.calls.last.request
    assert req.method == "POST" and req.headers["Authorization"].startswith("Basic ")
    sent = json.loads(req.content)
    assert sent["short_description"].startswith("[P2 High] payments-api") and HUMAN_ONLY in sent["description"]
    assert req.url.params["sysparm_display_value"] == "true"
    # still open: the earlier ticket is returned, nothing is created
    get = respx.get(f"{TABLE}/{SYS_ID}").mock(return_value=httpx.Response(200, json={"result": {
        "sys_id": SYS_ID, "number": "INC0010001", "state": "In Progress", "active": "true",
        "assigned_to": "Beth Anglin", "assignment_group": "Payments SRE", "sys_updated_on": "2026-12-11 14:00:00"}}))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    assert r.json()["result"] == "existing" and r.json()["number"] == "INC0010001" and post.call_count == 1
    assert get.calls.last.request.method == "GET"
    # force creates another one
    post.mock(return_value=created(number="INC0010002", sys_id="b" * 32))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow", "force": True})
    assert r.json()["result"] == "created" and r.json()["number"] == "INC0010002" and post.call_count == 2
    # history, with the ticket read back by sys_id
    hist = api.get(f"/clusters/{cluster}/handoffs", headers=viewer).json()
    assert [h["ref"] for h in hist] == ["INC0010002", "INC0010001"]
    assert hist[1]["status"] == "In Progress" and hist[1]["user"] == "engineer" and len(hist[1]["payload_hash"]) == 64
    respx.get(f"{TABLE}/{'b' * 32}").mock(return_value=httpx.Response(200, json={"result": {
        "sys_id": "b" * 32, "number": "INC0010002", "state": "Resolved", "active": "false",
        "assigned_to": "Beth Anglin", "assignment_group": "Payments SRE", "sys_updated_on": "2026-12-11 15:00:00"}}))
    hist = api.get(f"/clusters/{cluster}/handoffs?refresh=true", headers=viewer).json()
    assert hist[0]["status"] == "Resolved" and hist[0]["ticket"]["assigned_to"] == "Beth Anglin"
    assert hist[0]["ticket"]["sys_updated_on"] == "2026-12-11 15:00:00"
    audit = api.get("/audit", headers=admin).json()
    sends = [a for a in audit if a["action"] == "handoff_servicenow"]
    assert len(sends) == 3 and SECRET not in json.dumps(audit)


@respx.mock
def test_closed_ticket_is_not_reused(api, cluster):
    eng = login(api, "engineer")
    post = respx.post(TABLE).mock(return_value=created())
    api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    respx.get(f"{TABLE}/{SYS_ID}").mock(return_value=httpx.Response(200, json={"result": {
        "sys_id": SYS_ID, "number": "INC0010001", "state": "Closed", "active": "false"}}))
    post.mock(return_value=created(number="INC0010009", sys_id="c" * 32))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    assert r.json()["result"] == "created" and r.json()["number"] == "INC0010009"


@respx.mock
def test_servicenow_errors_are_502_without_secrets(api, cluster):
    eng = login(api, "engineer")
    respx.post(TABLE).mock(return_value=httpx.Response(403, json={"error": {"message": "Insufficient rights"}}))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    assert r.status_code == 502 and "403" in r.json()["detail"] and SECRET not in r.text
    assert api.get(f"/clusters/{cluster}/handoffs", headers=eng).json() == []
    audit = api.get("/audit", headers=login(api, "admin")).json()
    assert any(a["action"] == "handoff_failed" for a in audit)


def test_handoff_session_can_only_create_in_the_ticket_table():
    client = handoff.ServiceNowTickets({"instance": "dev99999", "username": "u", "password": SECRET})
    for method, path in (("POST", "/api/now/table/sys_user"), ("PATCH", f"/api/now/table/incident/{SYS_ID}"),
                         ("PUT", f"/api/now/table/incident/{SYS_ID}"), ("DELETE", f"/api/now/table/incident/{SYS_ID}"),
                         ("POST", "/api/now/table/incident/extra")):
        with pytest.raises(ConnectorError, match="refuses"):
            client.http.request(method, path)
    client.close()


def test_read_only_connector_still_refuses_writes():
    from error_log_analyzer.connectors.servicenow import ServiceNowClient

    client = ServiceNowClient({"instance": "dev99999", "username": "u", "password": SECRET})
    with pytest.raises(ConnectorError, match="read-only"):
        client.http.request("POST", "/api/now/table/incident")
    client.close()


# -- Teams --------------------------------------------------------------------------------------


@respx.mock
def test_post_to_teams(api, cluster):
    eng = login(api, "engineer")
    route = respx.post(url__startswith=WEBHOOK_ROUTE).mock(return_value=httpx.Response(202))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "teams"})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "posted" and r.json()["target"] == "teams"
    assert "TopSecretSignature" not in r.text
    req = route.calls.last.request
    assert req.url.params["sig"] == "TopSecretSignature0123456789"
    msg = json.loads(req.content)
    assert msg["type"] == "message" and msg["attachments"][0]["content"]["version"] == "1.4"
    assert HUMAN_ONLY in json.dumps(msg, ensure_ascii=False)
    hist = api.get(f"/clusters/{cluster}/handoffs", headers=eng).json()
    assert hist[0]["target"] == "teams" and hist[0]["status"] == "posted" and hist[0]["url"] is None
    route.mock(return_value=httpx.Response(404, text="Not found"))
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "teams"})
    assert r.status_code == 502 and "TopSecretSignature" not in r.text and "abc123" not in r.text


# -- permissions and configuration -------------------------------------------------------------


def test_permissions_and_unconfigured_targets(api, cluster):
    viewer, km, eng = login(api, "viewer"), login(api, "km"), login(api, "engineer")
    assert api.post(f"/clusters/{cluster}/handoff", headers=viewer, json={"target": "teams"}).status_code == 403
    assert api.post(f"/clusters/{cluster}/handoff/preview", headers=km, json={"target": "teams"}).status_code == 403
    assert api.get(f"/clusters/{cluster}/handoffs", headers=viewer).status_code == 200
    assert api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "email"}).status_code == 422
    assert api.post("/clusters/nope/handoff", headers=eng, json={"target": "teams"}).status_code == 404
    api.app.state.engine.settings.handoff = {}
    r = api.post(f"/clusters/{cluster}/handoff", headers=eng, json={"target": "servicenow"})
    assert r.status_code == 400 and "not configured" in r.json()["detail"]
    targets = api.get("/handoff/targets", headers=viewer).json()
    assert [t["configured"] for t in targets] == [False, False]


def test_nothing_sends_a_handoff_on_its_own(api, cluster):
    """Ingest, polling and guide generation never create tickets or post messages."""
    e = api.app.state.engine
    with respx.mock(assert_all_called=False) as router:
        anything = router.route().mock(return_value=httpx.Response(500))
        e.poll_once()
        e.cluster_detail(cluster)
        e.analyze_text("\n".join(demo_lines(20)), "again.log")
    assert not anything.called
    handoff.ensure_table(e.store)
    assert e.store.query("SELECT * FROM handoffs") == []
