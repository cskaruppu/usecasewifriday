"""Output sinks for the demo generator: files, Splunk HEC, Elasticsearch (_bulk) and Loki (push API).

Sinks are batched and resilient: an HTTP sink queues lines and a background thread
sends them, so a slow or stopped platform never blocks or crashes the generator. When a
platform is down the sink logs a warning, keeps a bounded buffer, backs off and retries.

Settings come from environment variables (CLI flags may override them):

=====================  =====================================  ==========================
Sink                   Variables                              Defaults
=====================  =====================================  ==========================
splunk (HEC)           SPLUNK_HEC_URL, SPLUNK_HEC_TOKEN,      https://localhost:8088,
                       SPLUNK_INDEX, SPLUNK_VERIFY_TLS        index main, verify off
elasticsearch          ELASTIC_URL, ELASTIC_INDEX,            http://localhost:9200,
                       ELASTIC_USER / ELASTIC_PASSWORD or     index logs-demo,
                       ELASTIC_API_KEY, ELASTIC_VERIFY_TLS    verify on
loki                   LOKI_URL, LOKI_TENANT, LOKI_USER /     http://localhost:3100,
                       LOKI_PASSWORD, LOKI_VERIFY_TLS         verify on
=====================  =====================================  ==========================
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

import httpx

from error_log_analyzer.demo.scenarios import APPS, LogLine, iso_ms

log = logging.getLogger("error_log_analyzer.demo.sinks")


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


class SinkError(RuntimeError):
    pass


class Sink:
    kind = "base"

    def __init__(self, name: str):
        self.name = name
        self.delivered: Counter[str] = Counter()  # per service
        self.failed = 0
        self.dropped = 0
        self.batches = 0
        self.last_error: str | None = None
        self.last_success: float | None = None
        self._stats_lock = threading.Lock()

    def write(self, lines: list[LogLine]) -> None:
        raise NotImplementedError

    def close(self, timeout: float = 10.0) -> None:
        pass

    def describe(self) -> str:
        return self.kind

    def _ok(self, lines: list[LogLine]) -> None:
        with self._stats_lock:
            self.batches += 1
            for line in lines:
                self.delivered[line.service] += 1
            self.last_success = time.time()
            self.last_error = None

    def snapshot(self) -> dict[str, Any]:
        with self._stats_lock:
            return {"type": self.kind, "target": self.describe(), "delivered": dict(self.delivered),
                    "delivered_total": sum(self.delivered.values()), "failed": self.failed,
                    "dropped": self.dropped, "batches": self.batches, "last_error": self.last_error,
                    "queued": self.queued()}

    def queued(self) -> int:
        return 0


# ---------------------------------------------------------------------------
# File
# ---------------------------------------------------------------------------


class FileSink(Sink):
    """Appends each app's lines to ``<dir>/<service>.log`` and flushes every batch."""

    kind = "file"

    def __init__(self, directory: str | Path, name: str = "file"):
        super().__init__(name)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def describe(self) -> str:
        return f"file {self.directory}"

    def path(self, service: str) -> Path:
        return self.directory / f"{service}.log"

    def write(self, lines: list[LogLine]) -> None:
        by_service: dict[str, list[LogLine]] = {}
        for line in lines:
            by_service.setdefault(line.service, []).append(line)
        for service, items in by_service.items():
            try:
                # newline="\n" keeps Unix line endings on Windows too, so every platform parses the same bytes.
                with open(self.path(service), "a", encoding="utf-8", newline="\n") as fh:
                    fh.write("".join(line.render() + "\n" for line in items))
                    fh.flush()
                self._ok(items)
            except OSError as exc:
                with self._stats_lock:
                    self.failed += len(items)
                    self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("File sink cannot write %s: %s", self.path(service), exc)


# ---------------------------------------------------------------------------
# HTTP sinks (background sender with buffer, back-off and retry)
# ---------------------------------------------------------------------------


class HTTPSink(Sink):
    batch_size = 500
    flush_interval = 1.0
    max_buffer = 50_000
    max_backoff = 30.0

    def __init__(self, name: str, *, timeout: float = 10.0, verify: bool = True,
                 transport: httpx.BaseTransport | None = None, start_thread: bool = True):
        super().__init__(name)
        self._client = httpx.Client(timeout=timeout, verify=verify, transport=transport)
        self._buf: deque[LogLine] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._backoff = 0.0
        self._retry_at = 0.0
        self._warned_at = 0.0
        self._closed = False
        self._thread = threading.Thread(target=self._run, name=f"sink-{name}", daemon=True)
        if start_thread:
            self._thread.start()

    # subclasses implement
    def _send(self, batch: list[LogLine]) -> None:
        raise NotImplementedError

    def queued(self) -> int:
        with self._lock:
            return len(self._buf)

    def write(self, lines: list[LogLine]) -> None:
        if not lines:
            return
        with self._lock:
            self._buf.extend(lines)
            overflow = len(self._buf) - self.max_buffer
            for _ in range(max(0, overflow)):
                self._buf.popleft()
        if overflow > 0:
            with self._stats_lock:
                self.dropped += overflow
        if len(self._buf) >= self.batch_size:
            self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self.flush_interval)
            self._wake.clear()
            self.flush()

    def flush(self, ignore_backoff: bool = False) -> bool:
        """Send everything queued. Returns False if the platform failed (lines stay queued)."""
        while True:
            if not ignore_backoff and time.monotonic() < self._retry_at:
                return False
            with self._lock:
                if not self._buf:
                    return True
                batch = [self._buf.popleft() for _ in range(min(self.batch_size, len(self._buf)))]
            try:
                self._send(batch)
            except Exception as exc:  # noqa: BLE001 - never let a sink take the generator down
                with self._lock:
                    self._buf.extendleft(reversed(batch))
                self._failed(exc)
                return False
            self._ok(batch)
            self._backoff = 0.0
            self._retry_at = 0.0

    def _failed(self, exc: Exception) -> None:
        self._backoff = min(self.max_backoff, (self._backoff * 2) or 1.0)
        self._retry_at = time.monotonic() + self._backoff
        msg = f"{type(exc).__name__}: {exc}"
        with self._stats_lock:
            self.last_error = msg[:500]
        now = time.monotonic()
        if now - self._warned_at > 30:
            self._warned_at = now
            log.warning("%s sink unavailable (%s); keeping %d lines queued, retrying in %.0fs",
                        self.name, msg[:300], self.queued(), self._backoff)

    def close(self, timeout: float = 10.0) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        if not self.flush(ignore_backoff=True):
            left = self.queued()
            with self._stats_lock:
                self.failed += left
            log.warning("%s sink: %d lines could not be delivered before exit", self.name, left)
        self._client.close()

    def _check(self, resp: httpx.Response, ok: tuple[int, ...] = (200, 201, 204)) -> None:
        if resp.status_code not in ok:
            raise SinkError(f"HTTP {resp.status_code} from {resp.request.url}: {resp.text[:300]}")


class SplunkHECSink(HTTPSink):
    """Splunk HTTP Event Collector: one JSON object per event, the raw line as ``event``."""

    kind = "splunk"

    def __init__(self, url: str | None = None, token: str | None = None, index: str | None = None,
                 verify: bool | None = None, name: str = "splunk", **kw: Any):
        self.url = (url or os.environ.get("SPLUNK_HEC_URL") or "https://localhost:8088").rstrip("/")
        self.token = token or os.environ.get("SPLUNK_HEC_TOKEN") or ""
        self.index = index or os.environ.get("SPLUNK_INDEX") or "main"
        verify = _env_bool("SPLUNK_VERIFY_TLS", False) if verify is None else verify
        super().__init__(name, verify=verify, **kw)
        if not self.token:
            log.warning("SPLUNK_HEC_TOKEN is not set; Splunk HEC will reject events")

    def describe(self) -> str:
        return f"splunk {self.url} index={self.index}"

    def payload(self, batch: list[LogLine]) -> str:
        return "\n".join(json.dumps({
            "time": round(line.epoch, 3), "host": line.host or line.service, "source": line.service,
            "sourcetype": APPS[line.service].sourcetype, "index": self.index, "event": line.render(),
        }, ensure_ascii=False) for line in batch)

    def _send(self, batch: list[LogLine]) -> None:
        resp = self._client.post(f"{self.url}/services/collector/event", content=self.payload(batch).encode("utf-8"),
                                 headers={"Authorization": f"Splunk {self.token}", "Content-Type": "application/json"})
        self._check(resp, (200,))
        try:
            code = resp.json().get("code", 0)
        except ValueError:
            code = 0
        if code not in (0, None):
            raise SinkError(f"HEC answered code {code}: {resp.text[:300]}")


def ecs_document(line: LogLine) -> dict[str, Any]:
    """Elastic Common Schema document (nested objects) for one line."""
    doc: dict[str, Any] = {
        "@timestamp": iso_ms(line.ts),
        "log": {"level": line.level, "logger": line.logger or line.service},
        "service": {"name": line.service, "version": line.version, "environment": line.env},
        "host": {"name": line.host or line.service},
        "message": line.message,
        "event": {"original": line.render(), "dataset": f"{line.service}.log"},
    }
    if line.trace_id:
        doc["trace"] = {"id": line.trace_id}
        doc["span"] = {"id": line.span_id}
    if line.exc:
        doc["error"] = {"stack_trace": line.exc}
    if line.thread:
        doc["process"] = {"thread": {"name": line.thread}}
    labels: dict[str, str] = {}
    for key, value in line.fields.items():
        if key == "method":
            doc.setdefault("http", {}).setdefault("request", {})["method"] = value
        elif key == "status" and isinstance(value, int):
            doc.setdefault("http", {}).setdefault("response", {})["status_code"] = value
        elif key == "route":
            doc["url"] = {"path": value}
        elif key == "latency_ms" and isinstance(value, int):
            doc["event"]["duration"] = value * 1_000_000
        elif key == "user":
            doc["user"] = {"name": value}
        elif key == "ip":
            doc["client"] = {"ip": value}
        else:
            labels[key] = str(value)
    if labels:
        doc["labels"] = labels
    return doc


class ElasticsearchSink(HTTPSink):
    """Elasticsearch / OpenSearch ``_bulk`` API with ECS-shaped documents."""

    kind = "elasticsearch"

    def __init__(self, url: str | None = None, index: str | None = None, user: str | None = None,
                 password: str | None = None, api_key: str | None = None, verify: bool | None = None,
                 name: str = "elasticsearch", **kw: Any):
        self.url = (url or os.environ.get("ELASTIC_URL") or "http://localhost:9200").rstrip("/")
        self.index = index or os.environ.get("ELASTIC_INDEX") or "logs-demo"
        self.user = user or os.environ.get("ELASTIC_USER")
        self.password = password or os.environ.get("ELASTIC_PASSWORD")
        self.api_key = api_key or os.environ.get("ELASTIC_API_KEY")
        verify = _env_bool("ELASTIC_VERIFY_TLS", True) if verify is None else verify
        super().__init__(name, verify=verify, **kw)

    def describe(self) -> str:
        return f"elasticsearch {self.url} index={self.index}"

    def payload(self, batch: list[LogLine]) -> str:
        action = json.dumps({"create": {"_index": self.index}})
        return "".join(f"{action}\n{json.dumps(ecs_document(line), ensure_ascii=False)}\n" for line in batch)

    def _send(self, batch: list[LogLine]) -> None:
        headers = {"Content-Type": "application/x-ndjson"}
        auth = None
        if self.api_key:
            headers["Authorization"] = f"ApiKey {self.api_key}"
        elif self.user:
            auth = (self.user, self.password or "")
        resp = self._client.post(f"{self.url}/_bulk", content=self.payload(batch).encode("utf-8"),
                                 headers=headers, auth=auth)
        self._check(resp, (200,))
        body = resp.json()
        if body.get("errors"):
            errors = [item for item in body.get("items", [])
                      if next(iter(item.values()), {}).get("error")]
            if len(errors) == len(batch):
                raise SinkError(f"bulk rejected every document: {json.dumps(errors[0])[:300]}")
            with self._stats_lock:
                self.failed += len(errors)
                self.last_error = json.dumps(errors[0])[:300] if errors else None
            log.warning("Elasticsearch rejected %d of %d documents: %s", len(errors), len(batch),
                        json.dumps(errors[0])[:200] if errors else "")


class LokiSink(HTTPSink):
    """Grafana Loki push API; one stream per (service_name, env)."""

    kind = "loki"

    def __init__(self, url: str | None = None, tenant: str | None = None, user: str | None = None,
                 password: str | None = None, verify: bool | None = None, name: str = "loki", **kw: Any):
        self.url = (url or os.environ.get("LOKI_URL") or "http://localhost:3100").rstrip("/")
        self.tenant = tenant or os.environ.get("LOKI_TENANT")
        self.user = user or os.environ.get("LOKI_USER")
        self.password = password or os.environ.get("LOKI_PASSWORD")
        verify = _env_bool("LOKI_VERIFY_TLS", True) if verify is None else verify
        super().__init__(name, verify=verify, **kw)

    def describe(self) -> str:
        return f"loki {self.url}"

    def payload(self, batch: list[LogLine]) -> dict[str, Any]:
        streams: dict[tuple[str, str], list[list[str]]] = {}
        for line in sorted(batch, key=lambda ln: ln.ts):
            ns = int(line.ts.timestamp()) * 1_000_000_000 + line.ts.microsecond * 1000
            streams.setdefault((line.service, line.env), []).append([str(ns), line.render()])
        return {"streams": [{"stream": {"service_name": svc, "env": env}, "values": values}
                            for (svc, env), values in streams.items()]}

    def _send(self, batch: list[LogLine]) -> None:
        headers = {"Content-Type": "application/json"}
        if self.tenant:
            headers["X-Scope-OrgID"] = self.tenant
        auth = (self.user, self.password or "") if self.user else None
        resp = self._client.post(f"{self.url}/loki/api/v1/push", content=json.dumps(self.payload(batch)).encode(),
                                 headers=headers, auth=auth)
        self._check(resp, (200, 204))


SINK_ALIASES = {"file": "file", "files": "file", "splunk": "splunk", "hec": "splunk", "elasticsearch": "elasticsearch",
                "elastic": "elasticsearch", "es": "elasticsearch", "opensearch": "elasticsearch", "loki": "loki"}


def canonical_sink(name: str) -> str:
    try:
        return SINK_ALIASES[name.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown sink {name!r} (use file, splunk, elasticsearch or loki)") from None


def build_sink(name: str, *, file_dir: str | Path = "data/live", overrides: dict[str, Any] | None = None) -> Sink:
    """Create a sink by name. ``overrides`` holds CLI values such as ``splunk_url`` or ``elastic_index``."""
    o = overrides or {}
    kind = canonical_sink(name)
    if kind == "file":
        return FileSink(file_dir)
    if kind == "splunk":
        return SplunkHECSink(url=o.get("splunk_url"), token=o.get("splunk_token"), index=o.get("splunk_index"))
    if kind == "elasticsearch":
        return ElasticsearchSink(url=o.get("elastic_url"), index=o.get("elastic_index"), user=o.get("elastic_user"),
                                 password=o.get("elastic_password"), api_key=o.get("elastic_api_key"))
    return LokiSink(url=o.get("loki_url"))
