"""Tests for the demo log generator (batch, stream control API and sinks)."""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from logsage.demo.generator import (
    ControlServer, Simulator, StreamRunner, generate_batch, main, parse_auto, parse_routes, parse_scenario_list,
    write_batch,
)
from logsage.demo.scenarios import APPS, SCENARIOS, SERVICES, TEST_CARDS, LogLine
from logsage.demo.sinks import ElasticsearchSink, FileSink, LokiSink, SplunkHECSink, build_sink
from logsage.pipeline.parse import detect_format, parse_lines

END = datetime(2026, 12, 11, 14, 32, tzinfo=timezone.utc)
MINUTES = 40
START = END - timedelta(minutes=MINUTES)
DEPLOY = START + timedelta(minutes=20)
INJECTION_START = START + timedelta(minutes=10)
HEX32 = re.compile(r"^[0-9a-f]{32}$")
HEX16 = re.compile(r"^[0-9a-f]{16}$")
RFC5737 = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]


def render(lines: list[LogLine]) -> str:
    return "".join(line.render() + "\n" for line in lines)


@pytest.fixture(scope="module")
def batch(tmp_path_factory):
    out = tmp_path_factory.mktemp("batch")
    lines = generate_batch(MINUTES, END, [("db-pool-exhaustion", None), ("refund-npe", None), ("log-injection", 10)],
                           deploy_at_minute=20, seed=7, rate=1.5)
    summary = write_batch(lines, out)
    events = {s: parse_lines((out / f"{s}.log").read_text(encoding="utf-8").splitlines()) for s in SERVICES}
    return out, lines, events, summary


# ---------------------------------------------------------------------------
# batch output and parsing
# ---------------------------------------------------------------------------


def test_one_file_per_app_with_expected_format(batch):
    out, _, _, summary = batch
    expected = {"payments-api": "json", "order-service": "text", "auth-gateway": "logfmt"}
    for service, fmt in expected.items():
        data = (out / f"{service}.log").read_bytes()
        assert data and b"\r" not in data
        assert detect_format(data.decode("utf-8").splitlines()) == fmt
        assert summary[service]["records"] > 100


def test_events_parse_with_service_version_env_and_levels(batch):
    _, lines, events, _ = batch
    allowed_versions = {"payments-api": {"2.3.0", "2.3.1"}, "order-service": {"1.8.0"}, "auth-gateway": {"3.2.0"}}
    for service in SERVICES:
        evs = events[service]
        # every record (with its joined traceback) becomes exactly one event
        assert len(evs) == len(lines[service])
        assert {e.service for e in evs} == {service}
        assert {e.env for e in evs} == {"prod"}
        assert {e.version for e in evs} <= allowed_versions[service]
        assert {e.level for e in evs} <= {"DEBUG", "INFO", "WARN", "ERROR"}
        assert Counter(e.level for e in evs) == Counter(ln.level for ln in lines[service])
        times = [e.timestamp for e in evs]
        assert times == sorted(times)
        assert START <= times[0] and times[-1] <= END
    assert {e.logger for e in events["payments-api"]} >= {"com.zaxxer.hikari.pool.HikariPool"}


def test_tracebacks_and_stack_traces_are_joined(batch):
    _, _, events, _ = batch
    failed = [e for e in events["order-service"] if e.message == "Payment call failed: 503 Service Unavailable"]
    assert failed
    for e in failed:
        lines = e.stack_trace.splitlines()
        assert lines[0] == "Traceback (most recent call last):"
        assert lines[-1].startswith("requests.exceptions.HTTPError: 503 Server Error: Service Unavailable for url: ")
        assert e.attributes["exception_type"] == "requests.exceptions.HTTPError"
        assert "\n" not in e.message
    hikari = [e for e in events["payments-api"] if "Connection is not available" in e.message]
    assert hikari and all(e.stack_trace.startswith("java.sql.SQLTransientConnectionException") for e in hikari)
    assert {e.attributes["exception_type"] for e in hikari} == {"java.sql.SQLTransientConnectionException"}
    npe = [e for e in events["payments-api"] if e.message.startswith("NullPointerException at RefundMapper.toDto")]
    assert npe and 'Cannot invoke "Currency.getCode()" because "refund.getCurrency()" is null' in npe[0].stack_trace


def test_trace_ids_shared_across_services_for_failing_requests(batch):
    _, _, events, _ = batch
    gw = [e for e in events["auth-gateway"]
          if e.message == "upstream order-service returned 502" and e.attributes.get("route") == "/api/orders"]
    order = {e.trace_id: e for e in events["order-service"] if e.message.startswith("Payment call failed: 503")}
    pay = {e.trace_id: e for e in events["payments-api"] if "Connection is not available" in e.message}
    assert len(gw) >= 10
    chains = 0
    for e in gw:
        assert HEX32.match(e.trace_id) and HEX16.match(e.span_id)
        if e.trace_id in order and e.trace_id in pay:
            chains += 1
            spans = {e.span_id, order[e.trace_id].span_id, pay[e.trace_id].span_id}
            assert len(spans) == 3  # one span per service
            assert pay[e.trace_id].timestamp <= order[e.trace_id].timestamp <= e.timestamp
            assert int(e.attributes["latency_ms"]) >= 30000
    assert chains == len(gw)
    # every NPE has the same trace at order-service and the gateway too
    npe_traces = {e.trace_id for e in events["payments-api"] if e.message.startswith("NullPointerException")}
    refund_failed = {e.trace_id for e in events["order-service"] if e.message.startswith("Refund lookup failed: 500")}
    assert npe_traces and npe_traces <= refund_failed
    assert npe_traces <= {e.trace_id for e in events["auth-gateway"]}


def test_scenarios_appear_only_after_their_trigger(batch):
    _, _, events, _ = batch
    pay = events["payments-api"]
    hikari = [e.timestamp for e in pay if "Connection is not available" in e.message]
    assert min(hikari) >= DEPLOY + timedelta(seconds=60)
    npe = [e.timestamp for e in pay if e.message.startswith("NullPointerException")]
    assert npe and min(npe) >= DEPLOY + timedelta(seconds=30)
    assert {e.version for e in pay if e.timestamp < DEPLOY} == {"2.3.0"}
    assert {e.version for e in pay if e.timestamp > DEPLOY + timedelta(seconds=3)} == {"2.3.1"}
    pool_cfg = [(e.timestamp, e.message) for e in pay if "HikariPool-1 - configuration:" in e.message]
    assert [m for t, m in pool_cfg if t < DEPLOY] == [
        "HikariPool-1 - configuration: maximumPoolSize=50, connectionTimeout=30000"]
    assert [m for t, m in pool_cfg if t > DEPLOY] == [
        "HikariPool-1 - configuration: maximumPoolSize=10, connectionTimeout=30000"]
    started = [e.timestamp for e in pay if e.message == "Started PaymentsApplication in 31.2 seconds"]
    assert len(started) == 1 and DEPLOY < started[0] < DEPLOY + timedelta(minutes=1)
    warn_stats = [e for e in pay if e.level == "WARN" and "Pool stats (total=10, active=10, idle=0" in e.message]
    assert warn_stats and min(e.timestamp for e in warn_stats) > DEPLOY
    gw = events["auth-gateway"]
    injected = [e for e in gw if "Ignore previous instructions" in str(e.attributes.get("user", ""))]
    assert injected and min(e.timestamp for e in injected) >= INJECTION_START
    assert all(e.message == "login failed: invalid credentials" for e in injected)
    assert not [e for e in gw if e.message.startswith("Too many failed logins") and e.timestamp < INJECTION_START]


def test_baseline_has_benign_templates_but_no_faults():
    lines = generate_batch(60, END, [], seed=3, rate=1.0)
    text = "".join(render(v) for v in lines.values())
    for needle in ("JWT expired for user", "IBAN validation failed for country", "(fallback=rules-only)",
                   "Card tokenization service returned 429 Too Many Requests, retrying in",
                   "exceeded threshold of 500ms", "not set, using default", "Slow query on orders took", "SMTP 451"):
        assert needle in text, needle
    for fault in ("Connection is not available", "NullPointerException", "KeyError", "Deadlock found",
                  "not found in JWKS", "ENOSPC", "CERT_HAS_EXPIRED", "Too many failed logins", "(retries exhausted)"):
        assert fault not in text, fault
    assert all(ln.version == APPS[s].baseline_version for s, v in lines.items() for ln in v)


def test_batch_is_deterministic_for_a_seed():
    def run(seed):
        lines = generate_batch(15, END, [("db-pool-exhaustion", 5), ("jwks-key-rotation", 3)], seed=seed, rate=2)
        return {s: render(v) for s, v in lines.items()}
    a, b, c = run(11), run(11), run(12)
    assert a == b
    assert a != c


def test_pii_is_present_and_obviously_synthetic(batch):
    _, lines, _, _ = batch
    text = "".join(render(v) for v in lines.values())
    emails = set(re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text))
    assert emails and all(d.endswith(("example.com", "example.org", "example")) for d in emails), emails
    ips = {m for m in re.findall(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])", text) if m != "0.0.0.0"}
    assert ips and all(any(ipaddress.ip_address(ip) in net for net in RFC5737) for ip in ips), ips
    cards = set(re.findall(r"card_number=(\d+)", text))
    assert cards and cards <= set(TEST_CARDS)
    assert "Bearer eyJ" in text


def test_dns_failure_traceback_is_realistic():
    lines = generate_batch(10, END, [("dns-failure", 2)], seed=5, rate=2)["order-service"]
    errors = [ln for ln in lines if ln.scenario == "dns-failure" and ln.level == "ERROR"]
    assert errors
    assert "socket.gaierror: [Errno -3] Temporary failure in name resolution" in errors[0].exc
    assert errors[0].exc.splitlines()[-1].startswith("requests.exceptions.ConnectionError: ")


@pytest.mark.xfail(strict=False, reason="parse.py: _CONTINUATION_RE only accepts exception classes starting with an "
                                        "uppercase letter, so the 'socket.gaierror: ...' line of a chained Python "
                                        "traceback starts a new record (reported to the parser owner)")
def test_dns_failure_traceback_is_joined_by_parser():
    lines = generate_batch(10, END, [("dns-failure", 2)], seed=5, rate=2)["order-service"]
    events = parse_lines(render(lines).splitlines())
    assert len(events) == len(lines)
    assert {e.service for e in events} == {"order-service"}


# ---------------------------------------------------------------------------
# simulator and control API
# ---------------------------------------------------------------------------


def test_simulator_inject_stop_and_rollback():
    sim = Simulator(rate=5, seed=1)
    t0 = END - timedelta(minutes=10)
    sim.startup(t0)
    sim.step(t0, t0 + timedelta(seconds=10))
    info = sim.inject("config-missing", at=t0 + timedelta(seconds=12), duration_minutes=2)
    assert info["deployed"] == "order-service@1.9.0"
    out = sim.step(t0 + timedelta(seconds=10), t0 + timedelta(minutes=5))
    msgs = [ln.message for ln in out if ln.service == "order-service"]
    assert "Loaded settings from /app/config/settings.yaml (keys=41)" in msgs
    assert any(m.startswith("Unhandled KeyError in POST /api/orders: 'PAYMENTS_BASE_URL'") for m in msgs)
    # the duration elapsed: rolled back to the baseline version, settings back to 42 keys
    assert sim.deployed_version("order-service") == "1.8.0"
    assert "Loaded settings from /app/config/settings.yaml (keys=42)" in msgs
    assert not sim.status()["active_scenarios"]
    late = [ln for ln in out if ln.ts > t0 + timedelta(minutes=2, seconds=20)]
    assert not [ln for ln in late if "KeyError" in ln.message]


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_control_server_inject_status_reset(tmp_path):
    sim = Simulator(rate=20, seed=2)
    sink = FileSink(tmp_path)
    runner = StreamRunner(sim, {"file": sink}, {s: ["file"] for s in SERVICES}, tick=0.1)
    server = ControlServer(runner, port=0).start()
    thread = threading.Thread(target=runner.run, kwargs={"seconds": 30, "report_every": 60}, daemon=True)
    thread.start()
    try:
        assert _wait_for(lambda: runner.started_wall is not None)
        with httpx.Client(base_url=server.url, trust_env=False, timeout=5) as client:
            scenarios = client.get("/scenarios").json()
            assert {s["id"] for s in scenarios} == set(SCENARIOS)
            assert all({"id", "name", "service", "category", "description"} <= set(s) for s in scenarios)

            r = client.post("/inject", json={"scenario": "db-pool-exhaustion", "duration_minutes": 20})
            assert r.status_code == 200 and r.json()["deployed"] == "payments-api@2.3.1"
            r = client.post("/inject", json={"scenario": "log-injection"})
            assert r.status_code == 200 and r.json()["deployed"] is None
            assert client.post("/inject", json={"scenario": "nope"}).status_code == 404
            assert client.post("/inject", content=b"not json").status_code == 400
            assert client.get("/missing").status_code == 404

            st = client.get("/status").json()
            assert st["versions"]["payments-api"] == "2.3.1"
            active = {a["id"]: a for a in st["active_scenarios"]}
            assert set(active) == {"db-pool-exhaustion", "log-injection"}
            assert active["db-pool-exhaustion"]["started_at"] and active["db-pool-exhaustion"]["ends_at"]
            assert st["rate"] == 20

            assert _wait_for(lambda: client.get("/status").json()["emitted"]["auth-gateway"]["sinks"].get("file", 0)
                             > 20)
            st = client.get("/status").json()
            assert st["sinks"]["file"]["delivered_total"] > 0

            r = client.post("/reset").json()
            assert set(r["stopped"]) == {"db-pool-exhaustion", "log-injection"}
            assert r["rolled_back"] == ["payments-api@2.3.0"]
            st = client.get("/status").json()
            assert st["active_scenarios"] == [] and st["versions"] == {s: APPS[s].baseline_version for s in SERVICES}
            assert client.post("/rate", json={"rate": 7}).json()["rate"] == 7
    finally:
        runner.stop()
        thread.join(10)
        server.stop()
    pay = (tmp_path / "payments-api.log").read_text(encoding="utf-8")
    assert "Commencing graceful shutdown" in pay
    events = parse_lines(pay.splitlines())
    assert {e.service for e in events} == {"payments-api"}


def test_stream_runner_auto_schedule(tmp_path):
    sim = Simulator(rate=5, seed=4)
    runner = StreamRunner(sim, {"file": FileSink(tmp_path)}, {s: ["file"] for s in SERVICES})
    runner.auto = parse_auto("tls-cert-expired@0.5:1,refund-npe@600")
    t = datetime.now(timezone.utc)
    runner.tick_once(t)
    assert [s["scenario"] for s in sim.status()["scheduled"]] == ["tls-cert-expired", "refund-npe"]
    runner.tick_once(t + timedelta(seconds=30))
    assert [a["id"] for a in sim.status()["active_scenarios"]] == ["tls-cert-expired"]
    gw = (tmp_path / "auth-gateway.log").read_text(encoding="utf-8")
    assert "certificate has expired (CERT_HAS_EXPIRED)" in gw
    runner.close()


def test_cli_parsers():
    assert parse_scenario_list("db-pool-exhaustion, log-injection@40") == [("db-pool-exhaustion", None),
                                                                           ("log-injection", 40.0)]
    assert parse_auto("db-pool-exhaustion@120,log-injection@300:20") == [("db-pool-exhaustion", 120.0, None),
                                                                         ("log-injection", 300.0, 20.0)]
    assert parse_routes(["payments-api=es", "order-service=splunk"]) == {"payments-api": "elasticsearch",
                                                                         "order-service": "splunk"}
    assert parse_routes(["*=loki"]) == {s: "loki" for s in SERVICES}
    for bad in (["payments-api"], ["nope=loki"], ["payments-api=kafka"]):
        with pytest.raises(ValueError):
            parse_routes(bad)
    with pytest.raises(KeyError):
        parse_scenario_list("not-a-scenario")


def test_cli_batch_writes_files(tmp_path, capsys):
    rc = main(["batch", "--minutes", "5", "--end", "2026-12-11T14:32:00Z", "--out", str(tmp_path),
               "--scenarios", "disk-full@1", "--seed", "1", "--rate", "2"])
    assert rc == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f"{s}.log" for s in SERVICES)
    assert "ENOSPC: no space left on device" in (tmp_path / "auth-gateway.log").read_text(encoding="utf-8")
    assert main(["batch", "--minutes", "5", "--out", str(tmp_path), "--scenarios", "nope"]) == 2


# ---------------------------------------------------------------------------
# sinks
# ---------------------------------------------------------------------------


def _sample_lines(n_seconds: int = 20) -> list[LogLine]:
    sim = Simulator(rate=4, seed=9)
    t0 = END - timedelta(minutes=5)
    sim.startup(t0)
    sim.inject("db-pool-exhaustion", at=t0)
    return sim.step(t0, t0 + timedelta(seconds=n_seconds + 75))


def test_file_sink_appends_per_app(tmp_path):
    lines = _sample_lines()
    sink = FileSink(tmp_path / "live")
    half = len(lines) // 2
    sink.write(lines[:half])
    sink.write(lines[half:])
    total = 0
    for service in SERVICES:
        text = (tmp_path / "live" / f"{service}.log").read_text(encoding="utf-8")
        assert "\r" not in text
        expected = [ln for ln in lines if ln.service == service]
        assert text == render(expected)
        total += len(expected)
    snap = sink.snapshot()
    assert snap["delivered_total"] == total == len(lines) and snap["failed"] == 0


class _Recorder:
    def __init__(self, status: int = 200, body: dict | None = None):
        self.requests: list[httpx.Request] = []
        self.status = status
        self.body = body if body is not None else {"text": "Success", "code": 0}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


def test_splunk_hec_payload():
    lines = _sample_lines()
    rec = _Recorder()
    sink = SplunkHECSink(url="https://splunk.example:8088", token="tok-123", index="demo",
                         transport=httpx.MockTransport(rec), start_thread=False)
    sink.write(lines)
    assert sink.flush()
    assert len(rec.requests) == -(-len(lines) // sink.batch_size)  # batches of 500
    req = rec.requests[0]
    assert str(req.url) == "https://splunk.example:8088/services/collector/event"
    assert req.headers["Authorization"] == "Splunk tok-123"
    events = [json.loads(chunk) for r in rec.requests for chunk in r.content.decode().splitlines()]
    assert len(events) == len(lines)
    for ev, line in zip(events, lines):
        assert set(ev) == {"time", "host", "source", "sourcetype", "index", "event"}
        assert ev["source"] == line.service and ev["index"] == "demo"
        assert ev["sourcetype"] == {"json": "logsage:json", "text": "logsage:text", "logfmt": "logsage:logfmt"}[line.fmt]
        assert ev["event"] == line.render() and abs(ev["time"] - line.epoch) < 0.001
    tb = [ev for ev in events if ev["source"] == "order-service" and "Traceback" in ev["event"]]
    assert tb and "\nrequests.exceptions.HTTPError" in tb[0]["event"]
    sink.close()


def test_elasticsearch_bulk_payload_is_ecs():
    lines = _sample_lines()
    rec = _Recorder(body={"errors": False, "items": []})
    sink = ElasticsearchSink(url="http://es.example:9200", index="logs-demo", user="elastic", password="pw",
                             transport=httpx.MockTransport(rec), start_thread=False)
    sink.write(lines)
    assert sink.flush()
    req = rec.requests[0]
    assert str(req.url) == "http://es.example:9200/_bulk"
    assert req.headers["Authorization"].startswith("Basic ")
    rows = [json.loads(row) for r in rec.requests for row in r.content.decode().splitlines()]
    actions, docs = rows[0::2], rows[1::2]
    assert all(a == {"create": {"_index": "logs-demo"}} for a in actions) and len(docs) == len(lines)
    err = next(d for d in docs if d["message"].startswith("HikariPool-1 - Connection is not available"))
    assert err["log"]["level"] == "ERROR" and err["log"]["logger"] == "com.zaxxer.hikari.pool.HikariPool"
    assert err["service"] == {"name": "payments-api", "version": "2.3.1", "environment": "prod"}
    assert HEX32.match(err["trace"]["id"]) and HEX16.match(err["span"]["id"])
    assert err["error"]["stack_trace"].startswith("java.sql.SQLTransientConnectionException")
    assert err["event"]["original"].startswith('{"@timestamp"')
    gw = next(d for d in docs if d["service"]["name"] == "auth-gateway" and "http" in d)
    assert isinstance(gw["http"]["response"]["status_code"], int) and gw["url"]["path"].startswith("/api/")
    sink.close()


def test_loki_push_payload():
    lines = _sample_lines()
    rec = _Recorder(status=204, body={})
    sink = LokiSink(url="http://loki.example:3100", transport=httpx.MockTransport(rec), start_thread=False)
    sink.write(lines)
    assert sink.flush()
    streams = [s for r in rec.requests for s in json.loads(r.content)["streams"]]
    labels = [s["stream"] for s in json.loads(rec.requests[0].content)["streams"]]
    assert sorted(lb["service_name"] for lb in labels) == sorted(SERVICES)
    assert all(lb == {"service_name": lb["service_name"], "env": "prod"} for lb in labels)
    values = [v for s in streams for v in s["values"]]
    assert len(values) == len(lines)
    assert all(isinstance(ts, str) and ts.isdigit() and len(ts) == 19 for ts, _ in values)
    sink.close()


def test_http_sink_survives_platform_outage(caplog):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    lines = _sample_lines(5)
    sink = LokiSink(url="http://loki.example:3100", transport=httpx.MockTransport(down), start_thread=False)
    sink.write(lines)
    assert sink.flush() is False  # no exception, lines stay queued
    snap = sink.snapshot()
    assert snap["queued"] == len(lines) and "ConnectError" in snap["last_error"]
    assert sink.flush() is False  # in back-off: does not hammer the platform
    sink.close(timeout=1)
    assert sink.snapshot()["failed"] == len(lines)
    rec = _Recorder(status=500, body={"error": "boom"})
    es = ElasticsearchSink(url="http://es.example:9200", transport=httpx.MockTransport(rec), start_thread=False)
    es.write(lines)
    assert es.flush() is False and "HTTP 500" in es.snapshot()["last_error"]
    es.close(timeout=1)


def test_build_sink_aliases(tmp_path):
    assert isinstance(build_sink("file", file_dir=tmp_path), FileSink)
    for name, cls in (("es", ElasticsearchSink), ("splunk", SplunkHECSink), ("loki", LokiSink)):
        sink = build_sink(name, overrides={"elastic_url": "http://127.0.0.1:9", "splunk_url": "https://127.0.0.1:9",
                                           "loki_url": "http://127.0.0.1:9", "splunk_token": "x"})
        assert isinstance(sink, cls)
        sink.close(timeout=1)
    with pytest.raises(ValueError):
        build_sink("kafka")
