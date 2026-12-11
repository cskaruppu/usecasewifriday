"""Live integration tests against real Elasticsearch, Splunk and Loki containers.

Skipped unless ``LOGSAGE_IT=1``. Endpoints and credentials can be overridden with environment variables
(defaults match the local docker setup):

    LOGSAGE_IT_ES_URL=http://localhost:9200     LOGSAGE_IT_ES_USER=elastic        LOGSAGE_IT_ES_PASSWORD=Changeme123
    LOGSAGE_IT_SPLUNK_URL=https://localhost:8089 LOGSAGE_IT_SPLUNK_USER=admin     LOGSAGE_IT_SPLUNK_PASSWORD=Changeme123!
    LOGSAGE_IT_HEC_URL=https://localhost:8088   LOGSAGE_IT_HEC_TOKEN=11111111-2222-3333-4444-555555555555
    LOGSAGE_IT_LOKI_URL=http://localhost:3100

Each test first writes a few events through the product's own ingestion API (test setup only: the
connectors never write), then reads them back through the connector. Data is tagged with a random
run id; the Elasticsearch index ``logsage-it-<run>`` is deleted afterwards. Splunk events go to
``main`` with source ``logsage-it``; Loki events use ``service_name="logsage-it"``.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
import pytest

from logsage.connectors.base import ConnectorError
from logsage.connectors.registry import build_source
from logsage.models import LogEvent, LogQuery

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("LOGSAGE_IT") != "1", reason="set LOGSAGE_IT=1 to run live integration tests"),
]

ES_URL = os.environ.get("LOGSAGE_IT_ES_URL", "http://localhost:9200")
ES_AUTH = (os.environ.get("LOGSAGE_IT_ES_USER", "elastic"), os.environ.get("LOGSAGE_IT_ES_PASSWORD", "Changeme123"))
SPLUNK_URL = os.environ.get("LOGSAGE_IT_SPLUNK_URL", "https://localhost:8089")
SPLUNK_AUTH = (os.environ.get("LOGSAGE_IT_SPLUNK_USER", "admin"),
               os.environ.get("LOGSAGE_IT_SPLUNK_PASSWORD", "Changeme123!"))
HEC_URL = os.environ.get("LOGSAGE_IT_HEC_URL", "https://localhost:8088")
HEC_TOKEN = os.environ.get("LOGSAGE_IT_HEC_TOKEN", "11111111-2222-3333-4444-555555555555")
LOKI_URL = os.environ.get("LOGSAGE_IT_LOKI_URL", "http://localhost:3100")

SERVICE = "logsage-it"
OTHER = "logsage-it-other"
STACK = "java.sql.SQLTransientConnectionException: HikariPool-1 - Connection is not available\n" \
        "\tat com.zaxxer.hikari.pool.HikariPool.getConnection(HikariPool.java:197)\n" \
        "\tat com.demo.payments.PaymentService.charge(PaymentService.java:88)"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class Dataset:
    """Five events inside the query window plus one 30 minutes earlier (outside it)."""

    def __init__(self) -> None:
        self.run = "it" + uuid.uuid4().hex[:10]
        self.base = _now() - timedelta(minutes=2)
        r, b = self.run, self.base
        self.records: list[dict[str, Any]] = [
            {"ts": b, "level": "ERROR", "service": SERVICE, "trace": f"{r}-t1", "stack": STACK,
             "msg": f"Connection is not available, request timed out ({r})"},
            {"ts": b + timedelta(seconds=10), "level": "WARN", "service": SERVICE, "trace": f"{r}-t2",
             "msg": f"Slow query took 2300 ms ({r})"},
            {"ts": b + timedelta(seconds=20), "level": "ERROR", "service": OTHER, "trace": f"{r}-t3",
             "msg": f"Upstream returned 503 ({r})"},
            {"ts": b + timedelta(seconds=30), "level": "INFO", "service": SERVICE, "trace": f"{r}-t4",
             "msg": f"Health check OK ({r})"},
            {"ts": b + timedelta(seconds=40), "level": "ERROR", "service": SERVICE, "trace": f"{r}-t5", "text": True,
             "msg": f"Payment declined by gateway ({r})"},
            {"ts": b - timedelta(minutes=30), "level": "ERROR", "service": SERVICE, "trace": f"{r}-t6",
             "msg": f"Old error outside the window ({r})"},
        ]

    def query(self, **kw: Any) -> LogQuery:
        kw.setdefault("start", self.base - timedelta(minutes=1))
        kw.setdefault("end", self.base + timedelta(minutes=3))
        kw.setdefault("text", self.run)
        return LogQuery(**kw)

    @staticmethod
    def text_line(rec: dict[str, Any]) -> str:
        ts = rec["ts"].strftime("%Y-%m-%d %H:%M:%S,000")
        return (f"{ts} {rec['level']} {rec['service']} 1.0.0 it [trace_id={rec['trace']}] demo.gateway - {rec['msg']}\n"
                f"{STACK}")

    def json_doc(self, rec: dict[str, Any]) -> dict[str, Any]:
        doc = {"timestamp": rec["ts"].isoformat().replace("+00:00", "Z"), "level": rec["level"],
               "service": rec["service"], "message": rec["msg"], "trace_id": rec["trace"], "run": self.run}
        if rec.get("stack"):
            doc["stack_trace"] = rec["stack"]
        return doc


def wait_for(fn: Callable[[], Any], ok: Callable[[Any], bool], timeout: float, what: str, interval: float = 2.0) -> Any:
    deadline = time.time() + timeout
    last: Any = None
    last_exc: Exception | None = None
    while time.time() < deadline:
        try:
            last = fn()
            if ok(last):
                return last
        except Exception as exc:  # noqa: BLE001 - retried until the deadline
            last_exc = exc
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {what}: last={last!r} error={last_exc!r}")


def by_trace(events: list[LogEvent]) -> dict[str, LogEvent]:
    return {e.trace_id: e for e in events if e.trace_id}


# ---------------------------------------------------------------------------
# Elasticsearch
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def es_data():
    data = Dataset()
    index = f"logsage-it-{data.run}"
    lines = []
    for rec in data.records:
        if rec.get("text"):  # a shipper that stored only the raw line
            doc: dict[str, Any] = {"@timestamp": rec["ts"].isoformat(), "service": {"name": rec["service"]},
                                   "message": Dataset.text_line(rec), "labels": {"run": data.run}}
        else:
            doc = {"@timestamp": rec["ts"].isoformat(), "log": {"level": rec["level"], "logger": "demo"},
                   "service": {"name": rec["service"], "version": "1.0.0"}, "message": rec["msg"],
                   "trace": {"id": rec["trace"]}, "host": {"name": "it-host"}, "labels": {"run": data.run}}
            if rec.get("stack"):
                doc["error"] = {"stack_trace": rec["stack"]}
        lines += [json.dumps({"index": {"_index": index}}), json.dumps(doc)]
    with httpx.Client(auth=ES_AUTH, timeout=30) as client:
        wait_for(lambda: client.get(ES_URL).status_code, lambda s: s == 200, 120, "Elasticsearch")
        resp = client.post(f"{ES_URL}/_bulk", params={"refresh": "wait_for"}, content="\n".join(lines) + "\n",
                           headers={"Content-Type": "application/x-ndjson"})
        assert resp.status_code == 200 and not resp.json()["errors"], resp.text[:500]
        yield data, index
        client.delete(f"{ES_URL}/{index}")


def es_source(index: str, **cfg: Any):
    return build_source({"name": "es-it", "type": "elasticsearch", "url": ES_URL, "username": ES_AUTH[0],
                         "password": ES_AUTH[1], "index": index, **cfg})


def test_es_connection(es_data):
    data, index = es_data
    status = es_source(index).test_connection()
    assert status.ok, status.detail
    assert status.version and status.version.startswith("8.")
    assert "matches 6 documents" in status.detail
    bad = es_source(index, password="wrong-password").test_connection()
    assert not bad.ok and "401" in bad.detail and "wrong-password" not in bad.detail


def test_es_fetch_window_and_parsing(es_data):
    data, index = es_data
    events = es_source(index).fetch(data.query())
    assert len(events) == 5, [e.message for e in events]
    assert [e.timestamp for e in events] == sorted(e.timestamp for e in events)
    t = by_trace(events)
    first = t[f"{data.run}-t1"]
    assert first.level == "ERROR" and first.service == SERVICE and "HikariPool.getConnection" in first.stack_trace
    raw = t[f"{data.run}-t5"]  # parsed from the raw line stored in message
    assert raw.level == "ERROR" and raw.message.startswith("Payment declined") and "PaymentService" in raw.stack_trace
    assert all(e.source == "es-it" and e.source_type == "elasticsearch" for e in events)


def test_es_filters(es_data):
    data, index = es_data
    src = es_source(index)
    assert {e.service for e in src.fetch(data.query(services=[SERVICE]))} == {SERVICE}
    assert len(src.fetch(data.query(services=[SERVICE]))) == 4
    assert [e.service for e in src.fetch(data.query(services=[OTHER]))] == [OTHER]
    errors = src.fetch(data.query(levels=["ERROR"]))
    assert sorted(e.trace_id for e in errors) == [f"{data.run}-t1", f"{data.run}-t3"]  # t5 has no level field
    [warn] = src.fetch(data.query(trace_ids=[f"{data.run}-t2"], text=None))
    assert warn.level == "WARN"
    assert len(src.fetch(data.query(max_rows=2))) == 2
    native = json.dumps({"match_phrase": {"message": "Upstream returned 503"}})
    [up] = src.fetch(data.query(native=native, text=None))
    assert up.trace_id == f"{data.run}-t3"
    with pytest.raises(ConnectorError):
        src.fetch(data.query(native='{"script": {"script": "true"}}'))


# ---------------------------------------------------------------------------
# Splunk
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def splunk_data():
    data = Dataset()
    with httpx.Client(verify=False, timeout=30) as client:
        wait_for(lambda: client.get(f"{SPLUNK_URL}/services/server/info", params={"output_mode": "json"},
                                    auth=SPLUNK_AUTH).status_code, lambda s: s == 200, 420, "Splunk REST", 5)
        wait_for(lambda: client.get(f"{HEC_URL}/services/collector/health").status_code, lambda s: s == 200,
                 420, "Splunk HEC", 5)
        payload = []
        for rec in data.records:
            event: Any = Dataset.text_line(rec) if rec.get("text") else data.json_doc(rec)
            payload.append(json.dumps({"time": rec["ts"].timestamp(), "host": "it-host", "source": "logsage-it",
                                       "sourcetype": "logsage:it:text" if rec.get("text") else "logsage:it",
                                       "index": "main", "event": event}))
        resp = client.post(f"{HEC_URL}/services/collector/event", content="\n".join(payload),
                           headers={"Authorization": f"Splunk {HEC_TOKEN}"})
        assert resp.status_code == 200, resp.text
    yield data


def splunk_source(**cfg: Any):
    return build_source({"name": "splunk-it", "type": "splunk", "url": SPLUNK_URL, "username": SPLUNK_AUTH[0],
                         "password": SPLUNK_AUTH[1], "verify_tls": False, "index": "main", "timeout_seconds": 60,
                         **cfg})


def test_splunk_connection():
    status = splunk_source().test_connection()
    assert status.ok, status.detail
    assert status.version and status.version.startswith("9.")
    bad = splunk_source(password="wrong-password").test_connection()
    assert not bad.ok and "401" in bad.detail and "wrong-password" not in bad.detail
    strict = splunk_source(verify_tls=True).test_connection()
    assert not strict.ok and "TLS certificate" in strict.detail


def test_splunk_fetch_window_and_parsing(splunk_data):
    data = splunk_data
    src = splunk_source()
    events = wait_for(lambda: src.fetch(data.query()), lambda evs: len(evs) >= 5, 180, "Splunk indexing")
    assert len(events) == 5, [e.message for e in events]
    assert [e.timestamp for e in events] == sorted(e.timestamp for e in events)
    t = by_trace(events)
    first = t[f"{data.run}-t1"]
    assert first.level == "ERROR" and first.service == SERVICE and "HikariPool" in first.stack_trace
    assert first.timestamp == data.base and first.attributes["splunk.source"] == "logsage-it"
    text = t[f"{data.run}-t5"]  # multi-line raw text event
    assert text.level == "ERROR" and text.message.startswith("Payment declined")
    assert "PaymentService.charge" in text.stack_trace
    assert t[f"{data.run}-t3"].service == OTHER


def test_splunk_filters_and_native(splunk_data):
    data = splunk_data
    src = splunk_source()
    wait_for(lambda: src.fetch(data.query()), lambda evs: len(evs) >= 5, 180, "Splunk indexing")
    [other] = src.fetch(data.query(services=[OTHER]))
    assert other.service == OTHER
    errors = src.fetch(data.query(levels=["ERROR"]))
    assert sorted(e.trace_id for e in errors) == [f"{data.run}-t1", f"{data.run}-t3", f"{data.run}-t5"]
    [warn] = src.fetch(data.query(trace_ids=[f"{data.run}-t2"], text=None))
    assert warn.level == "WARN"
    assert len(src.fetch(data.query(max_rows=2))) == 2
    [native] = src.fetch(data.query(native=f'index=main source="logsage-it" "{data.run}" level=WARN', text=None))
    assert native.trace_id == f"{data.run}-t2"
    with pytest.raises(ConnectorError, match="refused"):
        src.fetch(data.query(native=f'index=main "{data.run}" | collect index=summary'))


# ---------------------------------------------------------------------------
# Loki
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def loki_data():
    data = Dataset()
    values = []
    for rec in sorted(data.records, key=lambda r: r["ts"]):
        line = Dataset.text_line(rec) if rec.get("text") else json.dumps(
            {**data.json_doc(rec), "service": SERVICE})
        ns = int(rec["ts"].timestamp()) * 1_000_000_000
        values.append([str(ns), line])
    body = {"streams": [{"stream": {"service_name": SERVICE, "env": "it"}, "values": values}]}
    with httpx.Client(timeout=30) as client:
        wait_for(lambda: client.get(f"{LOKI_URL}/ready").status_code, lambda s: s == 200, 120, "Loki")
        resp = client.post(f"{LOKI_URL}/loki/api/v1/push", json=body)
        assert resp.status_code in (200, 204), resp.text
    yield data


def loki_source(**cfg: Any):
    return build_source({"name": "loki-it", "type": "loki", "url": LOKI_URL, **cfg})


def test_loki_connection():
    status = loki_source().test_connection()
    assert status.ok, status.detail
    assert status.version and status.version.startswith("3.")


def test_loki_fetch_window_and_parsing(loki_data):
    data = loki_data
    src = loki_source()
    events = wait_for(lambda: src.fetch(data.query()), lambda evs: len(evs) >= 5, 60, "Loki ingestion")
    assert len(events) == 5, [e.message for e in events]
    assert [e.timestamp for e in events] == sorted(e.timestamp for e in events)
    t = by_trace(events)
    first = t[f"{data.run}-t1"]
    assert first.level == "ERROR" and first.service == SERVICE and first.env == "it"
    assert "HikariPool" in (first.stack_trace or "")
    assert first.timestamp == data.base
    text = t[f"{data.run}-t5"]
    assert text.level == "ERROR" and "PaymentService.charge" in text.stack_trace


def test_loki_filters_and_native(loki_data):
    data = loki_data
    src = loki_source()
    wait_for(lambda: src.fetch(data.query()), lambda evs: len(evs) >= 5, 60, "Loki ingestion")
    assert len(src.fetch(data.query(services=[SERVICE]))) == 5
    assert src.fetch(data.query(services=["logsage-it-none"])) == []
    errors = src.fetch(data.query(levels=["ERROR"]))
    assert sorted(e.trace_id for e in errors) == [f"{data.run}-t1", f"{data.run}-t3", f"{data.run}-t5"]
    [warn] = src.fetch(data.query(trace_ids=[f"{data.run}-t2"], text=None))
    assert warn.level == "WARN"
    assert len(src.fetch(data.query(max_rows=2))) == 2
    native = f'{{service_name="{SERVICE}"}} |= "{data.run}" | json | level="WARN"'
    [n] = src.fetch(data.query(native=native, text=None))
    assert n.trace_id == f"{data.run}-t2"
    with pytest.raises(ConnectorError, match="log query"):
        src.fetch(data.query(native=f'count_over_time({{service_name="{SERVICE}"}}[1m])', text=None))
