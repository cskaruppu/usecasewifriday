"""Out-of-memory scenarios: JVM heap, Node.js heap and order-service workers, with Kubernetes restarts.

Each scenario runs alone in a short seeded batch. The tests check that the simulated container restarts
behave like Kubernetes (same pod, restartCount 1, 2, ...; nothing from the application while it is down,
callers refused meanwhile) and that the analyzer finds the out-of-memory error, the right KB article and
past incident, and the pod's OOMKilled events.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from error_log_analyzer.config import Settings
from error_log_analyzer.demo.generator import generate_batch
from error_log_analyzer.demo.scenarios import K8S_LOGGER, SCENARIOS
from error_log_analyzer.engine import Engine
from error_log_analyzer.pipeline.parse import parse_lines

ROOT = Path(__file__).resolve().parents[1]
END = datetime(2026, 12, 11, 14, 32, tzinfo=timezone.utc)
RESTART = re.compile(r"in pod (\S+) (?:was OOMKilled \(exit code 137\)|terminated with exit code 134 \(Error\)), "
                     r"restartCount=(\d+)")

# scenario -> (service, headline template text, its KB article, a past incident it should find)
CASES = {
    "jvm-heap-oom": ("payments-api", "Handler dispatch failed: java.lang.OutOfMemoryError: Java heap space",
                     "KB-0206", "INC-10248"),
    "node-heap-oom": ("auth-gateway", "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory",
                      "KB-0264", "INC-10316"),
    "memory-pressure": ("order-service", "Unhandled MemoryError in", "KB-0262", "INC-10259"),
}
# what callers log while the container is down
REFUSED = {"jvm-heap-oom": "Connection refused (host=payments-api)",
           "node-heap-oom": "connect() failed (111: Connection refused) while connecting to upstream",
           "memory-pressure": "upstream order-service connection refused (ECONNREFUSED)"}


@pytest.fixture(scope="module")
def batches():
    return {sid: generate_batch(22, END, [(sid, 2)], deploy_at_minute=2, seed=5, rate=1.0) for sid in CASES}


def _restarts(lines):
    """(time, pod, restartCount) of every container restart event, in time order."""
    out = []
    for ln in lines:
        m = RESTART.search(ln.message)
        if m and ln.logger == K8S_LOGGER:
            out.append((ln.ts, m.group(1), int(m.group(2))))
    return sorted(out)


def test_oom_scenarios_are_registered():
    jvm, node, mem = SCENARIOS["jvm-heap-oom"], SCENARIOS["node-heap-oom"], SCENARIOS["memory-pressure"]
    assert (jvm.service, jvm.category, jvm.trigger, jvm.target_version) == ("payments-api", "Resource", "deploy", "2.3.2")
    assert (node.service, node.category, node.trigger) == ("auth-gateway", "Resource", "immediate")
    assert mem.category == "Resource" and "KB-0263" in mem.kb_ids and "INC-10194" in mem.incident_ids
    for sc in (jvm, node, mem):
        assert sc.outage is not None and "RB-020" in sc.kb_ids


@pytest.mark.parametrize("scenario_id", sorted(CASES))
def test_container_restarts_keep_the_pod_and_count_up(scenario_id, batches):
    service = CASES[scenario_id][0]
    events = _restarts(batches[scenario_id][service])
    assert len(events) >= 2, events
    assert len({pod for _, pod, _ in events}) == 1  # kubelet restarts the container in the same pod
    assert [n for _, _, n in events] == list(range(1, len(events) + 1))
    for ln in batches[scenario_id][service]:
        if ln.logger == K8S_LOGGER:  # Kubernetes fields the analyzer reads
            assert ln.fields["pod"] == events[0][1] and ln.fields["namespace"] and ln.fields["node"]


@pytest.mark.parametrize("scenario_id", sorted(CASES))
def test_the_service_is_silent_while_its_container_restarts(scenario_id, batches):
    service = CASES[scenario_id][0]
    lines = batches[scenario_id][service]
    callers = [ln for svc, items in batches[scenario_id].items() for ln in items]
    refused = checked = 0
    for ts, _, n in _restarts(lines):
        starts = [ln.ts for ln in lines if ln.rollout == f"{service}#restart-{n}"]
        if not starts:  # the batch ended before the container came back
            continue
        back = min(starts)
        checked += 1
        assert 8 <= (back - ts).total_seconds() <= 330  # the kubelet back-off: 10 s, doubling, at most 5 minutes
        app = [ln for ln in lines if ts < ln.ts < back and ln.logger != K8S_LOGGER
               and ln.fields.get("component") != "ingress"]
        assert app == [], [ln.message for ln in app]
        refused += sum(1 for ln in callers if ts < ln.ts < back and REFUSED[scenario_id] in ln.message)
    assert checked >= 1 and refused > 0


def test_jvm_heap_climbs_with_full_gcs_before_the_first_oom(batches):
    lines = batches["jvm-heap-oom"]["payments-api"]
    first_oom = min(ln.ts for ln in lines if "OutOfMemoryError" in ln.message)
    before = [ln for ln in lines if ln.ts < first_oom]
    assert any("Pause Full (G1 Compaction Pause)" in ln.message for ln in before)
    assert any("max_entries=unbounded" in ln.message for ln in before)
    heap = [int(m.group(1)) for ln in before if (m := re.search(r"JVM heap after GC: .*\((\d+)%\)", ln.message))]
    assert heap[0] < 50 < 85 < max(heap)
    assert any(ln.version == "2.3.2" and "Starting PaymentsApplication" in ln.message for ln in before)


def test_node_heap_oom_writes_the_v8_fatal_report(batches):
    fatal = [ln for ln in batches["node-heap-oom"]["auth-gateway"] if ln.level == "FATAL"]
    assert fatal and all(ln.fields["stream"] == "stderr" for ln in fatal)
    rendered = fatal[0].render()
    for part in ("<--- Last few GCs --->", "Mark-Compact (reduce)", "<--- JS stacktrace --->",
                 "JavaScript heap out of memory"):
        assert part in rendered


@pytest.fixture(scope="module")
def engines(batches, tmp_path_factory):
    out = {}
    for sid in CASES:
        tmp = tmp_path_factory.mktemp(sid)
        settings = Settings.model_validate({
            "state_dir": str(tmp / "state"),
            "engine": {"clock": "data", "guide_delay_seconds": 0,
                       "labelled_templates": str(ROOT / "data" / "labelled_templates.csv")},
            "knowledge_governance": {"approved_dir": str(tmp / "kb-approved")},
            "integrations_file": str(tmp / "integrations.yaml"),
            "security": {"users_file": str(ROOT / "config" / "users.yaml")},
            "knowledge": [{"name": "local", "type": "local", "kb_dir": str(ROOT / "data" / "kb"),
                           "incidents_file": str(ROOT / "data" / "incidents.json"),
                           "apps_file": str(ROOT / "data" / "apps.yaml")}],
        })
        engine = Engine(settings)
        events = []
        for service, items in batches[sid].items():
            text = [row for item in items for row in item.render().splitlines()]
            events += parse_lines(text, default_service=service, source=f"test:{service}", source_type="file")
        engine.ingest(events, guide_delay=0)
        out[sid] = engine
    return out


def _cluster(engine, service, text):
    rows = [r for r in engine.list_clusters(window_minutes=24 * 60) if r["service"] == service and text in r["template"]]
    assert rows, text
    return max(rows, key=lambda r: r["count"])


@pytest.mark.parametrize("scenario_id", sorted(CASES))
def test_analyzer_finds_the_oom_with_its_runbook_and_precedent(scenario_id, engines):
    service, headline, kb_id, incident = CASES[scenario_id]
    engine = engines[scenario_id]
    d = engine.cluster_detail(_cluster(engine, service, headline)["cluster_id"])
    assert d["guide"]["category"] == "Resource"
    assert d["guide"]["confidence"]["band"] in ("high", "medium")
    assert d["kb"][0]["id"] == kb_id
    assert incident in {i["id"] for i in d["incidents"]}
    assert d["k8s"]["available"] and d["k8s"]["oomkilled"] >= 1


@pytest.mark.parametrize("scenario_id", sorted(CASES))
def test_oomkilled_events_show_the_pod_and_its_restarts(scenario_id, engines):
    service = CASES[scenario_id][0]
    engine = engines[scenario_id]
    d = engine.cluster_detail(_cluster(engine, service, "was OOMKilled")["cluster_id"])
    assert d["guide"]["category"] == "Resource"
    assert d["kb"][0]["id"] == "KB-0263" and "RB-020" in {k["id"] for k in d["kb"]}
    k8s = d["k8s"]
    assert [p["pod"] for p in k8s["pods"]] == [d["cluster"]["template"].split(" in pod ")[1].split()[0]]
    assert k8s["pods"][0]["oomkilled"] >= 1 and k8s["pods"][0]["restarts"] >= k8s["pods"][0]["oomkilled"]
    assert any(e["kind"] == "OOMKilled" for e in k8s["events"])
    assert d["similar"] and d["similar"]["count"] >= 1
