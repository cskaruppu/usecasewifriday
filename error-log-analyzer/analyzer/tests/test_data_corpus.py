"""Consistency tests for the synthetic demo corpus in data/ and its links to the generator scenarios."""

from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import pytest

from error_log_analyzer import models
from error_log_analyzer.demo.generator import generate_batch
from error_log_analyzer.demo.scenarios import APPS, BENIGN_SIGNATURES, CATEGORIES, SCENARIOS, SERVICES
from error_log_analyzer.knowledge.local import LocalProvider
from error_log_analyzer.pipeline.parse import parse_lines

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
PRODUCT = "TCS AI-Driven Application Error Log Analyzer"
END = datetime(2026, 12, 11, 14, 32, tzinfo=timezone.utc)
SAMPLE_START = END - timedelta(minutes=90)
SAMPLE_DEPLOY = SAMPLE_START + timedelta(minutes=63)


@pytest.fixture(scope="module")
def provider() -> LocalProvider:
    return LocalProvider("demo", {"kb_dir": str(DATA / "kb"), "incidents_file": str(DATA / "incidents.json"),
                                  "apps_file": str(DATA / "apps.yaml"),
                                  "deployments_file": str(DATA / "deployments.json")})


@pytest.fixture(scope="module")
def kb(provider):
    return {a.id: a for a in provider.articles()}


@pytest.fixture(scope="module")
def incidents(provider):
    return {i.id: i for i in provider.incidents()}


@lru_cache(maxsize=None)
def scenario_text(scenario_id: str) -> str:
    """All rendered lines of a 20-minute window with the scenario starting at minute 5."""
    lines = generate_batch(20, END, [(scenario_id, 5)], seed=3, rate=1.5)
    return "".join(line.render() + "\n" for items in lines.values() for line in items)


def signature_hits(text: str, signatures) -> list[str]:
    """Same rule as the retriever: case-insensitive substring, signatures of at least 6 characters."""
    low = text.lower()
    return [s for s in signatures if len(s.strip()) >= 6 and s.strip().lower() in low]


# ---------------------------------------------------------------------------
# knowledge base
# ---------------------------------------------------------------------------


def test_kb_articles_parse_with_all_sections(kb):
    files = sorted((DATA / "kb").glob("*.md"))
    assert 30 <= len(files) == len(kb)
    for path in files:
        article_id = re.match(r"^((?:KB|RB)-\d{3,4})-", path.name).group(1)
        a = kb[article_id]
        assert path.read_bytes().count(b"\r") == 0
        assert a.title and a.category in CATEGORIES, a.id
        assert set(a.apps) <= set(SERVICES), a.id
        assert a.symptoms and a.cause and a.verification, a.id
        assert len(a.diagnostic_steps) >= 2 and len(a.resolution_steps) >= 1, a.id
        assert not [s for s in a.diagnostic_steps if "[change]" in s], f"{a.id}: change step under diagnostics"
        assert all(len(s) >= 6 for s in a.signatures), a.id
        assert len(a.tags) >= 2, a.id
    # no article for code defects on purpose: the refund-npe demo shows a new defect with no known fix
    assert {a.category for a in kb.values()} == set(CATEGORIES) - {"Code defect"}
    # only the release guide and the generic gateway runbook (found by the rollback search) have no signatures
    assert [a.id for a in kb.values() if not a.signatures] == ["KB-0150", "RB-015"]


def test_runbooks_are_found_by_the_rollback_search(kb, provider):
    for app in provider.apps():
        rb = kb[app.runbook]
        assert app.runbook.startswith("RB-")
        assert "rollback" in rb.title.lower() or "rollback" in [t.lower() for t in rb.tags]
        assert app.service in rb.apps


def test_kb_uses_the_product_name():
    texts = [p.read_text(encoding="utf-8") for p in (DATA / "kb").glob("*.md")]
    assert not [t for t in texts if "logsage" in t.lower()]
    assert any(PRODUCT in t for t in texts)
    assert PRODUCT in next((DATA / "kb").glob("KB-0301-*.md")).read_text(encoding="utf-8")
    assert "logsage" not in (DATA / "incidents.json").read_text(encoding="utf-8").lower()


# ---------------------------------------------------------------------------
# scenarios <-> knowledge
# ---------------------------------------------------------------------------


def test_scenario_categories_match_the_model():
    assert list(CATEGORIES) == list(models.CATEGORIES)
    assert {sc.category for sc in SCENARIOS.values()} <= set(CATEGORIES)
    assert len(SCENARIOS) == 15


def test_scenario_references_exist(kb, incidents):
    for sc in SCENARIOS.values():
        assert sc.service in SERVICES
        for kid in sc.kb_ids:
            assert kid in kb, (sc.id, kid)
            assert kb[kid].id.startswith("RB-") or kb[kid].category == sc.category, (sc.id, kid)
            assert sc.service in kb[kid].apps, (sc.id, kid)
            assert any(step.startswith("[change]") for step in kb[kid].resolution_steps), (sc.id, kid)
        for iid in sc.incident_ids:
            assert iid in incidents, (sc.id, iid)
            assert incidents[iid].service == sc.service
            assert set(incidents[iid].kb_refs) & set(sc.kb_ids), (sc.id, iid)
        assert bool(sc.kb_ids) == bool(sc.incident_ids) == (sc.id != "refund-npe")
    assert SCENARIOS["refund-npe"].kb_ids == [] and SCENARIOS["refund-npe"].incident_ids == []
    assert SCENARIOS["db-pool-exhaustion"].kb_ids == ["KB-0213", "RB-007"]
    assert "INC-10234" in SCENARIOS["db-pool-exhaustion"].incident_ids


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_scenario_output_matches_its_knowledge(scenario_id, kb, incidents):
    sc = SCENARIOS[scenario_id]
    text = scenario_text(scenario_id)
    assert [s for s in sc.signatures if s not in text] == []
    for kid in sc.kb_ids:
        sigs = kb[kid].signatures
        assert signature_hits(text, sigs) == sigs, f"{kid} signatures missing from {scenario_id} output"
    for iid in sc.incident_ids:
        assert signature_hits(text, [incidents[iid].error_signature]), iid


def test_refund_npe_matches_no_kb_article_or_incident(kb, incidents):
    lines = generate_batch(20, END, [("refund-npe", 5)], seed=3, rate=1.5)["payments-api"]
    npe = [ln for ln in lines if ln.scenario == "refund-npe" and ln.level == "ERROR"]
    assert npe
    for ln in npe[:5]:
        text = ln.message + "\n" + (ln.exc or "")
        assert "NullPointerException" in text
        for a in kb.values():
            assert not signature_hits(text, a.signatures), a.id
        for i in incidents.values():
            assert not signature_hits(text, [i.error_signature]), i.id


def test_baseline_warn_and_error_lines_are_covered_by_kb(kb):
    lines = generate_batch(90, END, [], seed=5, rate=1.5)
    signatures = [s for a in kb.values() for s in a.signatures]
    seen = Counter()
    uncovered = []
    for items in lines.values():
        for ln in items:
            if ln.level in ("WARN", "ERROR"):
                text = ln.message + "\n" + (ln.exc or "")
                if not signature_hits(text, signatures):
                    uncovered.append(f"{ln.service} {ln.level} {ln.message}")
                for name, sig in BENIGN_SIGNATURES.items():
                    if sig in text:
                        seen[name] += 1
    assert uncovered == []
    # every benign recurring template showed up in 90 minutes, and each has its own article
    assert set(seen) == set(BENIGN_SIGNATURES)
    for sig in BENIGN_SIGNATURES.values():
        assert any(signature_hits(sig, a.signatures) or sig.lower() in " ".join(a.signatures).lower()
                   for a in kb.values()), sig


# ---------------------------------------------------------------------------
# incidents, CMDB, deployments, labelled templates
# ---------------------------------------------------------------------------


def test_incidents(incidents, kb):
    assert 45 <= len(incidents) <= 60
    raw_ids = re.findall(r'"id":\s*"(INC-\d+)"', (DATA / "incidents.json").read_text(encoding="utf-8"))
    assert len(raw_ids) == len(set(raw_ids)) == len(incidents)
    assert {i.category for i in incidents.values()} == set(CATEGORIES)
    for i in incidents.values():
        assert i.title and i.description and i.resolution and i.error_signature, i.id
        assert i.service in SERVICES, i.id
        assert datetime(2026, 1, 1, tzinfo=timezone.utc) <= i.opened_at < datetime(2026, 12, 11, tzinfo=timezone.utc)
        assert 25 <= i.minutes_to_resolve <= 300, i.id
        assert set(i.kb_refs) <= set(kb), i.id
    # a few historical incidents had no article (one-off code defects); most link one
    assert sum(1 for i in incidents.values() if i.kb_refs) >= 0.8 * len(incidents)
    inc = incidents["INC-10234"]
    assert inc.opened_at == datetime(2026, 8, 14, 14, 20, tzinfo=timezone.utc)
    assert inc.minutes_to_resolve == 42
    assert (inc.service, inc.category) == ("payments-api", "Resource")
    assert inc.kb_refs == ["KB-0213", "RB-007"]
    assert "maximum-pool-size" in inc.description and "50 to 10" in inc.description


def test_apps(provider):
    apps = {a.service: a for a in provider.apps()}
    assert set(apps) == set(SERVICES)
    expected = {"payments-api": ("Payments Platform", 1, "json", "RB-007"),
                "order-service": ("Orders team", 2, "text", "RB-012"),
                "auth-gateway": ("Identity team", 1, "logfmt", "RB-015")}
    for service, (owner, crit, fmt, runbook) in expected.items():
        a = apps[service]
        assert (a.owner_team, a.criticality, a.log_format, a.runbook) == (owner, crit, fmt, runbook)
        assert a.log_format == APPS[service].fmt
    # the call chain gateway -> order-service -> payments-api is described both ways
    assert "order-service" in apps["auth-gateway"].downstream and "auth-gateway" in apps["order-service"].upstream
    assert "payments-api" in apps["order-service"].downstream and "order-service" in apps["payments-api"].upstream


def test_deployments(provider):
    deps = provider.deployments()
    assert 8 <= len(deps) <= 20
    assert {d.service for d in deps} <= set(SERVICES)
    assert all(d.time.tzinfo is not None for d in deps)
    prod = [d for d in deps if d.env == "prod"]
    for service in SERVICES:
        before = [d for d in prod if d.service == service and d.time < SAMPLE_START]
        assert max(before, key=lambda d: d.time).version == APPS[service].baseline_version, service
    release = [d for d in prod if d.service == "payments-api" and d.version == "2.3.1"]
    assert len(release) == 1
    assert release[0].time == SAMPLE_DEPLOY
    assert (release[0].previous_version, release[0].change_id) == ("2.3.0", "CHG0032157")
    assert provider.deployments(since=SAMPLE_START) == release


def test_labelled_templates():
    with open(DATA / "labelled_templates.csv", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["template", "category", "service"]
        rows = list(reader)
    counts = Counter(r["category"] for r in rows)
    assert set(counts) == set(CATEGORIES)
    assert min(counts.values()) >= 15
    templates = [r["template"] for r in rows]
    assert len(templates) == len(set(templates))
    assert {r["service"] for r in rows} <= set(SERVICES) | {""}
    labels = {r["template"]: r for r in rows}
    for sc in SCENARIOS.values():
        for service, _level, template in sc.templates:
            assert template in labels, (sc.id, template)
            row = labels[template]
            assert row["service"] == service
            # the failing service's own template carries the scenario category; callers see a dependency failure
            want = sc.category if service == sc.service else "Dependency / third-party API"
            assert row["category"] == want, (sc.id, template, row["category"])


# ---------------------------------------------------------------------------
# sample logs
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sample_events():
    out = {}
    for service in SERVICES:
        path = DATA / "sample_logs" / f"{service}.log"
        assert path.stat().st_size < 3_000_000
        out[service] = parse_lines(path.read_text(encoding="utf-8").splitlines())
    return out


def test_sample_logs_tell_the_release_story(sample_events):
    for service, events in sample_events.items():
        assert {e.service for e in events} == {service}
        assert SAMPLE_START <= events[0].timestamp and events[-1].timestamp <= END
    pay = sample_events["payments-api"]
    assert {e.version for e in pay if e.timestamp < SAMPLE_DEPLOY} == {"2.3.0"}
    assert {e.version for e in pay if e.timestamp > SAMPLE_DEPLOY + timedelta(seconds=3)} == {"2.3.1"}
    hikari = [e for e in pay if "Connection is not available" in e.message]
    npe = [e for e in pay if e.message.startswith("NullPointerException")]
    assert len(hikari) > 100 and len(npe) > 5
    assert min(e.timestamp for e in hikari + npe) > SAMPLE_DEPLOY
    errors_before = [e for e in pay if e.level == "ERROR" and e.timestamp < SAMPLE_DEPLOY]
    assert len(errors_before) < 10
    gw = sample_events["auth-gateway"]
    assert any("Ignore previous instructions" in e.raw for e in gw)
    assert {e.version for e in sample_events["order-service"]} == {"1.8.0"}
    assert {e.version for e in gw} == {"3.2.0"}
