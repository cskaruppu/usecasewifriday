"""Severity explained, correlation without trace ids, impact if not fixed, and why the fix is proposed."""

import json
from datetime import timedelta

from error_log_analyzer.agent.evidence import cited_ids
from error_log_analyzer.agent.graph import _normalise_draft
from error_log_analyzer.engine import Engine
from error_log_analyzer.pipeline.parse import parse_lines
from error_log_analyzer.pipeline.scoring import SEVERITY_THRESHOLDS, severity, severity_explained

from tests.conftest import T0, demo_lines


def _engine(settings, lines):
    e = Engine(settings)
    e.ingest(parse_lines(lines, source="test", source_type="file"), guide_delay=0)
    e.drain_queue()
    return e


def _cluster(e, service, text):
    return next(c for c in e.list_clusters(window_minutes=240) if c["service"] == service and text in c["template"])


# -- severity ---------------------------------------------------------------


def test_severity_explained_adds_up_and_matches_severity():
    d = severity_explained("ERROR", 1, 12.0, True, app_name="Payments API", deploy_label="first seen after 2.3.1")
    assert d["severity"] == "P1" and d["label"] == "Critical"
    assert [r["factor"] for r in d["reasons"]] == ["Log level", "Application tier", "Error rate, last 15 minutes",
                                                   "New since deploy"]
    assert d["points"] == sum(r["points"] for r in d["reasons"]) == 5.5
    assert d["reasons"][1]["value"] == "tier 1 (Payments API)"
    assert d["thresholds"] == SEVERITY_THRESHOLDS
    # a warning from a low-tier service at a trickle is low priority; the same line from tier 1 is not
    assert severity_explained("WARN", 4, 0.2, False)["label"] == "Low"
    assert severity_explained("WARN", 1, 0.2, True)["severity"] == "P3"
    for args in [("FATAL", 1, 60, True), ("ERROR", 2, 5, False), ("WARN", 3, 0, False), ("INFO", 0, 0, False)]:
        assert severity_explained(*args)["severity"] == severity(*args)


def test_cluster_detail_explains_severity_per_level_and_platform(settings):
    e = _engine(settings, demo_lines())
    d = e.cluster_detail(_cluster(e, "payments-api", "HikariPool")["cluster_id"])
    sd = d["severity_detail"]
    assert sd["severity"] == d["severity"] == d["cluster"]["severity"]
    assert sd["levels"] == {"ERROR": 28} and sd["by_platform"] == {"file": {"ERROR": 28}}
    assert any(r["factor"] == "New since deploy" and r["points"] == 1.0 for r in sd["reasons"])


# -- correlation without trace ids ------------------------------------------------


def _untraced_lines() -> list[str]:
    """payments-api pool errors and order-service 503s with no trace ids, over steady order-service noise."""
    lines = []
    for i in range(40):
        ts = T0 + timedelta(seconds=30 * i)
        lines.append(json.dumps({"@timestamp": ts.isoformat(), "level": "WARN", "service": "order-service",
                                 "message": f"Slow response from inventory-service took {900 + i}ms"}))
        if i >= 20:
            lines.append(json.dumps({"@timestamp": ts.isoformat(), "level": "ERROR", "service": "payments-api",
                                     "message": "HikariPool-1 - Connection is not available, request timed out "
                                                "after 30000ms"}))
            lines.append(json.dumps({"@timestamp": (ts + timedelta(seconds=2)).isoformat(), "level": "ERROR",
                                     "service": "order-service",
                                     "message": "Payment call failed: 503 Service Unavailable from payments-api"}))
    return lines


def _with_dependency(settings):
    e = Engine(settings)
    e.apps["payments-api"].upstream = ["order-service"]  # order-service calls payments-api
    e.apps["order-service"].downstream = ["payments-api"]
    e.ingest(parse_lines(_untraced_lines(), source="test", source_type="file"), guide_delay=0)
    e.drain_queue()
    return e


def test_correlation_without_trace_ids_uses_dependency_map_and_timing(settings):
    e = _with_dependency(settings)
    pool = _cluster(e, "payments-api", "HikariPool")
    calls = _cluster(e, "order-service", "Payment call failed")
    noise = _cluster(e, "order-service", "Slow response")

    corr = e.cluster_detail(pool["cluster_id"])["correlation"]
    assert corr["method"] == "time+dependency" and corr["traces"] == 0
    assert "probable" in corr["note"]
    assert corr["origin"] == "payments-api"
    assert [(h["service"], h["relation"]) for h in corr["hops"]] == [("payments-api", "origin"),
                                                                     ("order-service", "caller")]
    caller = corr["hops"][1]
    assert set(caller["clusters"]) == {calls["cluster_id"]}  # steady background noise is not a burst
    assert noise["cluster_id"] not in caller["clusters"]
    assert caller["evidence"] and all(x.startswith("log:") for x in caller["evidence"])

    # seen from the caller, the callee that failed first is the origin
    corr2 = e.cluster_detail(calls["cluster_id"])["correlation"]
    assert corr2["origin"] == "payments-api"
    assert {h["service"]: h["relation"] for h in corr2["hops"]} == {"payments-api": "origin",
                                                                    "order-service": "this service"}


def test_no_dependency_no_timing_link(settings):
    e = _engine(settings, _untraced_lines())  # the CMDB has no upstream/downstream for these services
    corr = e.cluster_detail(_cluster(e, "payments-api", "HikariPool")["cluster_id"])["correlation"]
    assert corr["hops"] == [] and corr["method"] is None


def test_timing_only_guide_says_probable_not_proven(settings):
    e = _with_dependency(settings)
    d = e.cluster_detail(_cluster(e, "order-service", "Payment call failed")["cluster_id"])
    g = d["guide"]
    hyp = next(h for h in g["hypotheses"] if "payments-api" in h["cause"])
    assert "may originate" in hyp["cause"] and "no shared trace ids" in hyp["cause"]
    assert any("probable, not proven" in r and "payments-api" in r for r in g["fix_rationale"])


# -- impact if not fixed ------------------------------------------------------------


def test_impact_counts_requests_projects_and_names_affected_services(settings):
    e = _engine(settings, demo_lines())
    d = e.cluster_detail(_cluster(e, "payments-api", "HikariPool")["cluster_id"])
    im = d["impact"]
    assert im["affected_requests"] == 28 and im["basis"] == "distinct trace ids"
    assert im["label"] == "failed requests"
    assert im["rate_per_min"] == round(28 / 15, 2) and im["previous_rate_per_min"] == 0
    assert im["trend"] == "new"
    assert im["projected_next_hour"] == round(28 / 15 * 60)
    assert [s["service"] for s in im["affected_services"]] == ["order-service"]
    assert im["business"] == {"display_name": "Payments API", "tier": 1, "owner_team": "Payments Platform"}
    assert im["precedent"]["incident"] == "INC-90001" and im["precedent"]["minutes_to_resolve"] == 42
    assert im["summary"].startswith("If nothing is done: About 112 more failed requests in the next hour")
    assert "order-service already affected" in im["summary"]
    assert d["guide"]["impact_summary"] == im["summary"]


def test_impact_lists_callers_at_risk_and_warn_wording(settings):
    e = _with_dependency(settings)
    e.apps["order-service"].upstream = ["web-shop"]
    im = e.cluster_detail(_cluster(e, "payments-api", "HikariPool")["cluster_id"])["impact"]
    assert im["basis"] == "log events (no trace ids)"
    assert [r["service"] for r in im["at_risk_services"]] == ["web-shop"]
    assert im["at_risk_services"][0]["why"] == "calls order-service"
    noise = e.cluster_detail(_cluster(e, "order-service", "Slow response")["cluster_id"])["impact"]
    assert noise["label"] == "requests with warnings"
    assert noise["progression"].startswith("Warnings only so far")


# -- why this fix --------------------------------------------------------------------


def test_fix_rationale_cites_evidence_for_every_reason(settings):
    e = _engine(settings, demo_lines())
    cid = _cluster(e, "payments-api", "HikariPool")["cluster_id"]
    d = e.cluster_detail(cid)
    pack, _ = e.build_evidence(cid)
    valid = pack.citation_ids()
    why = d["guide"]["fix_rationale"]
    assert len(why) >= 4
    for reason in why:
        assert reason.rstrip().endswith("]") and cited_ids(reason, valid), reason
    text = " ".join(why)
    assert "KB-9001" in text and "deploy:payments-api@2.3.1" in text and "INC-90001" in text
    assert "human approval" in text
    note = d["guide"]["handoff_note"]
    assert "If not fixed: If nothing is done" in note and "Severity:" in note and "Why this fix:" in note


def test_cited_ids_matches_whole_ids_only():
    valid = {"log:1", "log:118", "KB-9001", "deploy:payments-api@2.3"}
    assert cited_ids("see log:118 and KB-9001.", valid) == {"log:118", "KB-9001"}
    assert cited_ids("released as deploy:payments-api@2.3.1 [log:1]", valid) == {"log:1"}


def test_llm_rationale_keeps_only_cited_reasons(settings):
    e = _engine(settings, demo_lines())
    pack, sev = e.build_evidence(_cluster(e, "payments-api", "HikariPool")["cluster_id"])
    valid = pack.citation_ids()
    draft = {"summary": "pool", "category": "Resource", "hypotheses": [], "resolution_steps": [],
             "fix_rationale": ["The signature matches the pool article [KB-9001].",
                               "Trust me, this is the fix.",
                               "An invented article says so [KB-0000].",
                               42]}
    g = _normalise_draft(draft, pack, sev, "test-model", valid)
    assert g.fix_rationale == ["The signature matches the pool article [KB-9001]."]


def test_runbook_is_not_offered_as_a_cause(settings):
    e = _engine(settings, demo_lines())
    g = e.cluster_detail(_cluster(e, "payments-api", "HikariPool")["cluster_id"])["guide"]
    assert all(h["evidence"] != ["RB-9007"] for h in g["hypotheses"])
    assert any(s["source"] == "RB-9007" for s in g["resolution_steps"])  # still cited where it belongs
