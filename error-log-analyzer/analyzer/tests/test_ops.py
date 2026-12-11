"""Operations features: overview heatmap, queues, reports, knowledge approval, governance, tenant scope, Ask."""

import sqlite3

import pytest
import yaml
from fastapi.testclient import TestClient

from error_log_analyzer.api.main import create_app
from error_log_analyzer.store import Store

from tests.conftest import demo_lines


@pytest.fixture
def api(settings, tmp_path):
    # two clients: payments-api belongs to Client A, order-service to Client B
    (tmp_path / "apps.yaml").write_text(yaml.safe_dump({"apps": [
        {"service": "payments-api", "display_name": "Payments API", "owner_team": "Payments Platform",
         "criticality": 1, "client": "Client A", "cloud": "Azure", "sme_group": "Payments DB SMEs"},
        {"service": "order-service", "display_name": "Orders", "owner_team": "Commerce", "criticality": 2,
         "client": "Client B", "cloud": "AWS"}]}))
    app = create_app(settings, start_background=False)
    with TestClient(app) as client:
        h = login(client, "engineer")
        up = client.post("/analyze/upload", json={"filename": "p.log", "text": "\n".join(demo_lines(60))}, headers=h)
        assert up.status_code == 200
        client.clusters = up.json()["clusters"]
        yield client


def login(client, user):
    r = client.post("/auth/login", json={"username": user, "password": f"{user}-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_overview_heatmap_trends_and_sla(api):
    h = login(api, "manager")
    o = api.get("/ops/overview?window=1440", headers=h).json()
    rows = {r["key"]: r for r in o["heatmap"]["rows"]}
    assert set(rows) == {"Client A", "Client B"} and rows["Client A"]["total"] == 28
    assert len(rows["Client A"]["counts"]) == len(o["buckets"]) == 12
    assert sum(o["new_vs_known"]["new"]) == 56 and sum(o["new_vs_known"]["known"]) == 0  # all under a day old
    assert o["top_signatures"][0]["cluster_id"] in api.clusters
    assert {"on_track", "at_risk", "likely_breach"} <= set(o["sla"])
    by_service = api.get("/ops/overview?window=1440&dim=service", headers=h).json()["heatmap"]["rows"]
    assert {r["key"] for r in by_service} == {"payments-api", "order-service"}
    assert api.get("/ops/overview?dim=colour", headers=h).status_code == 400


def test_queues_route_by_confidence(api):
    q = api.get("/ops/queues", headers=login(api, "engineer")).json()
    assert set(q) == {"act", "review", "sme", "pending"}
    placed = [c for rows in q.values() for c in rows]
    assert {c["cluster_id"] for c in placed} == set(api.clusters)
    assert all(c["routing"]["queue"] == name for name, rows in q.items() for c in rows)


def test_handover_and_health_reports(api):
    h = login(api, "viewer")
    ho = api.get("/reports/handover?hours=24", headers=h).json()
    assert {o["cluster_id"] for o in ho["open"]} == set(api.clusters)
    assert ho["narrative"] and ho["by"] == "evidence"
    md = api.get("/reports/handover.md?hours=24", headers=h).text
    assert md.startswith("# Shift handover") and "| Status | Sev |" in md
    hr = api.get("/reports/health?period=week", headers=h).json()
    assert hr["recurring"] and hr["knowledge_gaps"] is not None
    assert api.get("/reports/health.md?period=day", headers=h).text.startswith("#")
    assert api.get("/reports/health?period=year", headers=h).status_code == 400


def test_knowledge_update_needs_a_second_person(api):
    eng, km, viewer = login(api, "engineer"), login(api, "km"), login(api, "viewer")
    gov = api.get("/kb/governance", headers=viewer).json()
    assert any(m["service"] == "order-service" for m in gov["missing_runbooks"])
    assert any(g["service"] == "order-service" for g in gov["no_match"])
    body = {"title": "Pool exhaustion after 2.3.1", "body": "Roll back 2.3.1, then raise maximumPoolSize to 30.",
            "cluster_id": api.clusters[0]}
    assert api.post("/kb/drafts", json=body, headers=viewer).status_code == 403
    d = api.post("/kb/drafts", json=body, headers=eng).json()
    assert d["status"] == "awaiting review" and d["apps"] == ["payments-api"]
    assert [x["id"] for x in api.get("/kb/drafts", headers=eng).json()] == [d["id"]]  # proposers see their own
    assert api.post(f"/kb/drafts/{d['id']}/review", json={"decision": "approve"}, headers=eng).status_code == 403
    ok = api.post(f"/kb/drafts/{d['id']}/review", json={"decision": "approve", "note": "checked"}, headers=km).json()
    assert ok["status"] == "approved" and ok["kb_id"] == "KB-U0001" and ok["reviewer"] == "km"
    assert api.post(f"/kb/drafts/{d['id']}/review", json={"decision": "reject"}, headers=km).status_code == 409
    hits = api.get("/kb/search?q=pool exhaustion maximumPoolSize", headers=eng).json()
    assert "KB-U0001" in [h["id"] for h in hits]


def test_admin_governance(api):
    assert api.get("/admin/governance", headers=login(api, "engineer")).status_code == 403
    g = api.get("/admin/governance", headers=login(api, "admin")).json()
    users = {u["username"]: u for u in g["users"]}
    assert users["l1"]["tenants"] == ["Client A"] and users["l1"]["persona"] == "l1"
    assert all("password" not in str(u).lower() and "$2" not in str(u) for u in g["users"])
    rules = {r["name"]: r for r in g["masking"]["rules"]}
    assert rules["EMAIL"]["count"] >= 30  # the demo lines carry e-mail addresses
    assert g["retention"]["stored_events"] > 0 and g["retention"]["oldest"]
    assert g["roles"]["kb_approve"] and isinstance(g["llm_calls"], list)


def test_insights_extras(api):
    i = api.get("/insights", headers=login(api, "manager")).json()
    assert {"diagnosis_time", "accuracy_over_time", "calibration_over_time", "cross_client"} <= set(i)
    assert i["cross_client"]["enabled"] is False


def test_tenant_scope(api):
    l1 = login(api, "l1")  # Client A only
    assert {c["service"] for c in api.get("/clusters?window=100000", headers=l1).json()} == {"payments-api"}
    other = next(c["cluster_id"] for c in api.get("/clusters?window=100000", headers=login(api, "engineer")).json()
                 if c["service"] == "order-service")
    assert api.get(f"/clusters/{other}", headers=l1).status_code == 404
    assert api.post(f"/clusters/{other}/feedback", json={"action": "accept"}, headers=l1).status_code == 404
    assert api.get("/meta", headers=l1).json()["services"] == ["payments-api"]
    heat = api.get("/ops/overview?window=1440", headers=l1).json()["heatmap"]["rows"]
    assert [r["key"] for r in heat] == ["Client A"]
    assert [o["service"] for o in api.get("/reports/handover?hours=24", headers=l1).json()["open"]] == ["payments-api"]
    out = api.post("/ask", json={"question": "how many errors for Client B"}, headers=l1).json()
    assert "not in your clients" in out["answer"]
    out = api.post("/ask", json={"question": "how many errors in order-service"}, headers=l1).json()
    assert "not in your clients" in out["answer"]
    insights = api.get("/insights", headers=l1).json()
    assert {r["service"] for r in insights["by_app"]} == {"payments-api"}


def test_ask_translates_and_cites(api):
    out = api.post("/ask", json={"question": "Show similar DB timeouts in the last 7 days for Client A"},
                   headers=login(api, "engineer")).json()
    assert out["answer"].startswith("28 ") and "Client A" in out["answer"]
    langs = {t["language"]: t for t in out["translated"]}
    assert set(langs) == {"SPL", "Query DSL", "LogQL"}
    assert '"timed out"' in langs["SPL"]["query"] and 'service="payments-api"' in langs["SPL"]["query"]
    assert "timed out" in langs["LogQL"]["query"] and "match_phrase" in langs["Query DSL"]["query"]
    kinds = {c["kind"] for c in out["citations"]}
    assert "log" in kinds and "KB-9001" in {c["id"] for c in out["citations"]}


def test_store_migrates_an_old_database(tmp_path):
    db = tmp_path / "old.db"
    Store(db)._db.close()
    con = sqlite3.connect(db)  # turn it into a database from before tenants and manual estimates
    con.execute("DROP INDEX ix_events_tenant_ts")
    for table, col in (("events", "tenant"), ("events", "cloud"), ("feedback", "manual_minutes")):
        con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    con.commit()
    con.close()
    s = Store(db)
    cols = {r["name"] for r in s.query("PRAGMA table_info(events)")}
    assert {"tenant", "cloud"} <= cols
    assert "manual_minutes" in {r["name"] for r in s.query("PRAGMA table_info(feedback)")}


def test_same_upload_is_not_counted_twice(api):
    h = login(api, "engineer")
    before = {c["cluster_id"]: c["count"] for c in api.get("/clusters?window=100000", headers=h).json()}
    again = api.post("/analyze/upload", json={"filename": "copy.log", "text": "\n".join(demo_lines(60))}, headers=h)
    assert again.json()["duplicate"] is True and "already analyzed" in again.json()["note"]
    assert {c["cluster_id"]: c["count"] for c in api.get("/clusters?window=100000", headers=h).json()} == before
    forced = api.post("/analyze/upload", json={"filename": "copy.log", "text": "\n".join(demo_lines(60)),
                                               "force": True}, headers=h).json()
    assert forced["duplicate"] is False
    after = {c["cluster_id"]: c["count"] for c in api.get("/clusters?window=100000", headers=h).json()}
    assert all(after[k] == 2 * v for k, v in before.items())


def test_hops_carry_an_iso_first_error_time(api):
    d = api.get(f"/clusters/{api.clusters[0]}", headers=login(api, "engineer")).json()
    hops = d["correlation"]["hops"]
    assert hops and all(h["first_error_at"].startswith("2026-12-11T") for h in hops)


def test_merged_timeline_spans_services_and_folds_repeats(api):
    d = api.get(f"/clusters/{api.clusters[0]}", headers=login(api, "engineer")).json()
    tl = d["timeline"]
    assert set(tl["services"]) == {"payments-api", "order-service"} and tl["platforms"] == ["upload"]
    logs = [e for e in tl["entries"] if e["kind"] == "log"]
    assert sum(e["count"] for e in logs) == 56 and len(logs) == 2  # each service's burst is one entry
    assert [e["ts"] for e in tl["entries"]] == sorted(e["ts"] for e in tl["entries"])
    assert {e["relation"] for e in logs} <= {"origin", "this service", "caller", "callee", "shared trace", "related"}
    assert any(e["kind"] == "deploy" and "2.3.1" in e["text"] for e in tl["entries"])
    assert tl["entries"][0]["offset_s"] == 0
