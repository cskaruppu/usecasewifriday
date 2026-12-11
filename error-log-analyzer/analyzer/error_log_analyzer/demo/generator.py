"""Synthetic log generator for the TCS AI-Driven Application Error Log Analyzer demo.

Two modes::

    # A deterministic batch: one file per app covering a time window
    python -m error_log_analyzer.demo.generator batch --minutes 90 --end 2026-12-11T14:32:00Z --out data/sample_logs \\
        --scenarios db-pool-exhaustion,refund-npe,log-injection --deploy-at-minute 63 --seed 7 --rate 1.0

    # Real time, to files and/or Splunk HEC, Elasticsearch and Loki, with a control API
    python -m error_log_analyzer.demo.generator stream --rate 3 --file-dir data/live \\
        --route payments-api=elasticsearch --route order-service=splunk --route auth-gateway=loki --also-file \\
        --control-port 8765 --auto "db-pool-exhaustion@120,log-injection@300"

Control API (127.0.0.1 only): GET /status, GET /scenarios, POST /inject {"scenario": id,
"duration_minutes": 20}, POST /reset, POST /rate {"rate": 5}.

Only the standard library is needed here (httpx is used by the HTTP sinks), and the
code avoids POSIX-only features so it runs on Windows.
"""

from __future__ import annotations

import argparse
import heapq
import itertools
import json
import logging
import signal
import sys
import threading
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable

from error_log_analyzer.demo.scenarios import (
    APPS, BASELINE_BACKGROUND, ENV, KINDS, SCENARIOS, SERVICES, Background, Effect, LogLine, Scenario,
    get_scenario, new_request, pod_name, run_request, shutdown_lines, startup_lines,
)

log = logging.getLogger("error_log_analyzer.demo")

PRODUCT = "TCS AI-Driven Application Error Log Analyzer"
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None) -> datetime:
    if not value or value.lower() == "now":
        now = utcnow()
        return now.replace(microsecond=(now.microsecond // 1000) * 1000)
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


# ---------------------------------------------------------------------------
# Simulator
# ---------------------------------------------------------------------------


@dataclass
class Active:
    scenario: Scenario
    started_at: datetime
    effective_at: datetime
    ends_at: datetime | None
    state: dict[str, Any] = field(default_factory=dict)
    stopped: bool = False  # stop handling (rollback, history) done

    def live(self, t: datetime) -> bool:
        return self.started_at <= t < (self.ends_at or FAR_FUTURE)

    def info(self) -> dict[str, Any]:
        sc = self.scenario
        return {"id": sc.id, "name": sc.name, "service": sc.service, "category": sc.category,
                "started_at": iso(self.started_at), "effective_at": iso(self.effective_at),
                "ends_at": iso(self.ends_at)}


@dataclass(order=True)
class Scheduled:
    at: datetime
    seq: int
    scenario_id: str = field(compare=False)
    duration_minutes: float | None = field(default=None, compare=False)


class Simulator:
    """Deterministic (for a given seed and step sequence) model of the three apps.

    ``step(t0, t1)`` returns every line with a timestamp in ``(t0, t1]``. Lines for the
    future (a rollout's startup sequence) wait in a heap until their time comes, so the
    same code drives the batch and the real-time stream. All public methods are thread-safe.
    """

    def __init__(self, rate: float = 2.0, seed: int | None = None, env: str = ENV):
        self.rate = float(rate)
        self.seed = seed
        self.env = env
        self.rng = random.Random(seed)
        self.lock = threading.RLock()
        # service -> [(time, version, generation, config)] ; the last entry with time <= t applies
        self._timeline: dict[str, list[tuple[datetime, str, int, dict[str, Any]]]] = {
            s: [(EPOCH, APPS[s].baseline_version, 0, {})] for s in SERVICES}
        self.active: dict[str, Active] = {}
        self.history: list[dict[str, Any]] = []
        self.scheduled: list[Scheduled] = []
        self._pending: list[tuple[datetime, int, LogLine]] = []
        self._seq = itertools.count()
        self._next_fire: dict[str, datetime] = {}
        self._next_request: datetime | None = None
        self.emitted: Counter[str] = Counter()
        self.started_at: datetime | None = None
        self.clock: datetime | None = None  # end of the last step

    # -- state lookups used by scenarios ------------------------------------

    def _entry(self, service: str, t: datetime) -> tuple[datetime, str, int, dict[str, Any]]:
        entries = self._timeline[service]
        for entry in reversed(entries):
            if entry[0] <= t:
                return entry
        return entries[0]

    def version_at(self, service: str, t: datetime) -> str:
        return self._entry(service, t)[1]

    def host_at(self, service: str, t: datetime) -> str:
        _, version, gen, _ = self._entry(service, t)
        return pod_name(service, version, gen + (self.seed or 0) * 1000)

    def config_at(self, service: str, t: datetime) -> dict[str, Any]:
        return self._entry(service, t)[3]

    def deployed_version(self, service: str) -> str:
        return self._timeline[service][-1][1]

    def is_active(self, scenario_id: str, t: datetime) -> bool:
        a = self.active.get(scenario_id)
        return bool(a and a.effective_at <= t < (a.ends_at or FAR_FUTURE))

    # -- traffic -------------------------------------------------------------

    def _pick_kind(self) -> str:
        r = self.rng.random() * sum(k.weight for k in KINDS.values())
        for name, k in KINDS.items():
            r -= k.weight
            if r <= 0:
                return name
        return "checkout"

    def simulate(self, kind: str, end: datetime, forced: list[Effect] | None = None, **overrides: Any) -> list[LogLine]:
        """Lines of one request ending at ``end``; active scenarios may change its outcome."""
        req = new_request(self, kind, end, **overrides)
        effects = list(forced or [])
        for a in self.active.values():
            sc = a.scenario
            if kind in sc.kinds and a.effective_at <= end < (a.ends_at or FAR_FUTURE):
                if sc.rate >= 1.0 or self.rng.random() < sc.rate:
                    effects.append(sc.effect(a.state))
        return run_request(self, req, effects)

    def _interval(self, bg: Background) -> float:
        every = bg.every / max(self.rate, 0.05) if bg.per_rate else bg.every
        if bg.poisson:
            return self.rng.expovariate(1.0 / every)
        return max(0.05, every + self.rng.uniform(-bg.jitter, bg.jitter))

    def _emitters(self) -> Iterable[tuple[str, Background, Active | None]]:
        for bg in BASELINE_BACKGROUND:
            yield f"baseline:{bg.name}", bg, None
        for a in list(self.active.values()):
            for bg in a.scenario.background:
                yield f"{a.scenario.id}:{bg.name}", bg, a

    # -- deployments ---------------------------------------------------------

    def _push(self, lines: Iterable[LogLine], floor: datetime | None = None) -> None:
        for line in lines:
            if floor is not None and line.ts <= floor:
                line.ts = floor + timedelta(microseconds=1)
            heapq.heappush(self._pending, (line.ts, next(self._seq), line))

    def _deploy(self, service: str, version: str, at: datetime, config: dict[str, Any], reason: str,
                scenario: str | None = None) -> None:
        old = self._timeline[service][-1]
        # A new rollout supersedes one still starting up: drop that rollout's lines not yet written.
        before = len(self._pending)
        self._pending = [p for p in self._pending
                         if not (p[0] > at and p[2].rollout and p[2].rollout.startswith(f"{service}#"))]
        if len(self._pending) != before:
            heapq.heapify(self._pending)
        lines = shutdown_lines(self, service, at)
        switch = at + timedelta(seconds=2)
        self._timeline[service].append((switch, version, old[2] + 1, dict(config)))
        lines += startup_lines(self, service, at, version, config)
        for line in lines:
            line.scenario = scenario
            line.rollout = f"{service}#{old[2] + 1}"
        self._push(lines)
        self.history.append({"time": iso(at), "event": "deploy", "service": service, "version": version,
                             "previous_version": old[1], "reason": reason})
        log.info("Rollout %s %s -> %s at %s (%s)", service, old[1], version, iso(at), reason)

    def startup(self, at: datetime) -> None:
        """Start all apps at ``at`` (the first lines of a batch or stream)."""
        with self.lock:
            self.started_at = self.started_at or at
            self.clock = self.clock or at
            for service in SERVICES:
                gen_cfg = self._timeline[service][-1][3]
                self._push(startup_lines(self, service, at - timedelta(seconds=2), self.deployed_version(service),
                                         gen_cfg), floor=at)

    # -- scenario control ----------------------------------------------------

    def schedule(self, scenario_id: str, at: datetime, duration_minutes: float | None = None) -> None:
        get_scenario(scenario_id)
        with self.lock:
            heapq.heappush(self.scheduled, Scheduled(at, next(self._seq), scenario_id, duration_minutes))

    def inject(self, scenario_id: str, at: datetime | None = None,
               duration_minutes: float | None = None) -> dict[str, Any]:
        """Start a scenario now (or at ``at``). Deploy-triggered scenarios roll out their version first."""
        sc = get_scenario(scenario_id)
        with self.lock:
            at = at or utcnow()
            if self.clock and at < self.clock:
                at = self.clock
            return self._inject(sc, at, duration_minutes)

    def _inject(self, sc: Scenario, at: datetime, duration_minutes: float | None) -> dict[str, Any]:
        duration = duration_minutes if duration_minutes is not None else sc.default_duration_minutes
        ends_at = at + timedelta(minutes=duration) if duration else None
        deployed = None
        if sc.trigger == "deploy":
            # One rollout carries the configuration of every deploy scenario active on that service.
            config = dict(self._timeline[sc.service][-1][3])
            for a in self.active.values():
                if a.scenario.service == sc.service and a.scenario.trigger == "deploy" and a.live(at):
                    config.update(a.scenario.deploy_config)
            config.update(sc.deploy_config)
            if self.deployed_version(sc.service) != sc.target_version or config != self._timeline[sc.service][-1][3]:
                self._deploy(sc.service, sc.target_version or self.deployed_version(sc.service), at, config,
                             f"scenario {sc.id}", scenario=sc.id)
                deployed = f"{sc.service}@{sc.target_version}"
        prev = self.active.get(sc.id)
        state = prev.state if prev and prev.live(at) else {}
        active = Active(sc, at, at + timedelta(seconds=sc.ramp_seconds), ends_at, state)
        self.active[sc.id] = active
        for bg in sc.background:
            first = bg.first if bg.first is not None else self._interval(bg)
            self._next_fire[f"{sc.id}:{bg.name}"] = at + timedelta(seconds=first)
        if sc.on_start:
            lines = sc.on_start(self, at, state)
            for line in lines:
                line.scenario = sc.id
            self._push(lines)
        self.history.append({"time": iso(at), "event": "inject", "scenario": sc.id, "ends_at": iso(ends_at),
                             "deployed": deployed})
        log.info("Scenario %s started at %s%s", sc.id, iso(at), f" (rollout {deployed})" if deployed else "")
        return {"ok": True, "scenario": sc.id, "started_at": iso(at), "effective_at": iso(active.effective_at),
                "ends_at": iso(ends_at), "deployed": deployed}

    def _stop(self, scenario_id: str, at: datetime, reason: str) -> None:
        a = self.active.get(scenario_id)
        if not a or a.stopped:
            return
        a.stopped = True
        a.ends_at = at if a.ends_at is None or a.ends_at > at else a.ends_at
        for bg in a.scenario.background:
            self._next_fire.pop(f"{scenario_id}:{bg.name}", None)
        self.history.append({"time": iso(at), "event": "stop", "scenario": scenario_id, "reason": reason})
        log.info("Scenario %s stopped at %s (%s)", scenario_id, iso(at), reason)
        sc = a.scenario
        if sc.trigger == "deploy":
            others = [o for o in self.active.values() if o is not a and o.scenario.service == sc.service
                      and o.scenario.trigger == "deploy" and (o.ends_at is None or o.ends_at > at)]
            if not others and self.deployed_version(sc.service) != APPS[sc.service].baseline_version:
                self._deploy(sc.service, APPS[sc.service].baseline_version, at, {}, f"rollback after {sc.id}")

    def stop(self, scenario_id: str, at: datetime | None = None) -> None:
        with self.lock:
            self._stop(scenario_id, max(at or utcnow(), self.clock or EPOCH), "stopped")

    def reset(self, at: datetime | None = None) -> dict[str, Any]:
        """Stop every scenario and roll every service back to its baseline version."""
        with self.lock:
            at = max(at or utcnow(), self.clock or EPOCH)
            stopped = [sid for sid, a in self.active.items() if not a.stopped]
            for sid in stopped:
                a = self.active[sid]
                a.ends_at = at if a.ends_at is None or a.ends_at > at else a.ends_at
                a.stopped = True
                for bg in a.scenario.background:
                    self._next_fire.pop(f"{sid}:{bg.name}", None)
                self.history.append({"time": iso(at), "event": "stop", "scenario": sid, "reason": "reset"})
            self.scheduled.clear()
            rolled = []
            for service in SERVICES:
                if self.deployed_version(service) != APPS[service].baseline_version or self._timeline[service][-1][3]:
                    self._deploy(service, APPS[service].baseline_version, at, {}, "reset")
                    rolled.append(f"{service}@{APPS[service].baseline_version}")
            log.info("Reset at %s: stopped %s, rolled back %s", iso(at), stopped or "-", rolled or "-")
            return {"ok": True, "stopped": stopped, "rolled_back": rolled, "time": iso(at)}

    def set_rate(self, rate: float) -> None:
        with self.lock:
            self.rate = max(0.01, float(rate))

    # -- stepping ------------------------------------------------------------

    def step(self, t0: datetime, t1: datetime) -> list[LogLine]:
        """Advance from ``t0`` to ``t1`` and return the lines with timestamps in ``(t0, t1]`` in time order."""
        with self.lock:
            if self.started_at is None:
                self.startup(t0)
            for sid in [sid for sid, a in self.active.items() if a.ends_at and a.ends_at <= t0]:
                del self.active[sid]
            while self.scheduled and self.scheduled[0].at <= t1:
                item = heapq.heappop(self.scheduled)
                self._inject(get_scenario(item.scenario_id), max(item.at, t0), item.duration_minutes)
            for a in list(self.active.values()):
                if a.ends_at and a.ends_at <= t1 and not a.stopped:
                    self._stop(a.scenario.id, a.ends_at, "duration elapsed")
            new: list[LogLine] = []
            for key, bg, owner in list(self._emitters()):
                nxt = self._next_fire.get(key)
                if nxt is None:
                    nxt = t0 + timedelta(seconds=bg.first if bg.first is not None else self._interval(bg))
                while nxt <= t1:
                    if owner is None or owner.live(nxt):
                        lines = bg.emit(self, nxt, owner.state if owner else {})
                        if owner is not None:
                            for line in lines:
                                line.scenario = line.scenario or owner.scenario.id
                        new += lines
                    nxt += timedelta(seconds=self._interval(bg))
                self._next_fire[key] = nxt
            if self._next_request is None:
                self._next_request = t0 + timedelta(seconds=self.rng.expovariate(self.rate))
            while self._next_request <= t1:
                new += self.simulate(self._pick_kind(), self._next_request)
                self._next_request += timedelta(seconds=self.rng.expovariate(self.rate))
            self._push(new, floor=t0)
            out: list[LogLine] = []
            while self._pending and self._pending[0][0] <= t1:
                out.append(heapq.heappop(self._pending)[2])
            for line in out:
                self.emitted[line.service] += 1
            self.clock = t1
            return out

    # -- reporting -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self.lock:
            now = self.clock or utcnow()
            return {
                "product": PRODUCT,
                "component": "demo log generator",
                "clock": iso(now),
                "started_at": iso(self.started_at),
                "rate": self.rate,
                "seed": self.seed,
                "env": self.env,
                "versions": {s: self.deployed_version(s) for s in SERVICES},
                "baseline_versions": {s: APPS[s].baseline_version for s in SERVICES},
                "active_scenarios": [a.info() for a in self.active.values()
                                     if not a.stopped and (a.ends_at is None or a.ends_at > now)],
                "scheduled": [{"scenario": s.scenario_id, "at": iso(s.at), "duration_minutes": s.duration_minutes}
                              for s in sorted(self.scheduled)],
                "events_generated": dict(self.emitted),
                "history": self.history[-30:],
            }


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------


def parse_scenario_list(text: str | None) -> list[tuple[str, float | None]]:
    """``"a,b@45,c"`` -> [("a", None), ("b", 45.0), ("c", None)] (minutes or seconds, by caller)."""
    out: list[tuple[str, float | None]] = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        sid, _, at = part.partition("@")
        get_scenario(sid.strip())
        out.append((sid.strip(), float(at) if at.strip() else None))
    return out


def generate_batch(minutes: float, end: datetime, scenarios: list[tuple[str, float | None]] | None = None, *,
                   deploy_at_minute: float | None = None, immediate_at_minute: float | None = None,
                   duration_minutes: float | None = None, seed: int = 7, rate: float = 2.0,
                   env: str = ENV, step_seconds: float = 10.0) -> dict[str, list[LogLine]]:
    """Lines per service for the window ``end - minutes .. end``.

    Deploy-triggered scenarios start at ``deploy_at_minute`` (default two thirds into the
    window), immediate ones at ``immediate_at_minute`` (default one third), unless the
    entry gives its own minute (``"log-injection@40"``). Scenarios run to the end of the
    window unless ``duration_minutes`` is given.
    """
    start = end - timedelta(minutes=minutes)
    sim = Simulator(rate=rate, seed=seed, env=env)
    sim.startup(start)
    deploy_min = minutes * 2 / 3 if deploy_at_minute is None else deploy_at_minute
    immediate_min = minutes / 3 if immediate_at_minute is None else immediate_at_minute
    for sid, minute in scenarios or []:
        sc = get_scenario(sid)
        if minute is None:
            minute = deploy_min if sc.trigger == "deploy" else immediate_min
        sim.schedule(sid, start + timedelta(minutes=minute),
                     duration_minutes if duration_minutes is not None else minutes * 10)
    out: dict[str, list[LogLine]] = {s: [] for s in SERVICES}
    t = start
    while t < end:
        t1 = min(t + timedelta(seconds=step_seconds), end)
        for line in sim.step(t, t1):
            out[line.service].append(line)
        t = t1
    return out


def write_batch(lines: dict[str, list[LogLine]], out_dir: str | Path) -> dict[str, dict[str, Any]]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {}
    for service, items in lines.items():
        path = out / f"{service}.log"
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for line in items:
                fh.write(line.render() + "\n")
        levels = Counter(line.level for line in items)
        summary[service] = {"file": str(path), "records": len(items), "bytes": path.stat().st_size,
                            "levels": dict(levels)}
    return summary


# ---------------------------------------------------------------------------
# Stream
# ---------------------------------------------------------------------------


class StreamRunner:
    """Runs a ``Simulator`` in real time and sends each tick's lines to the routed sinks."""

    def __init__(self, sim: Simulator, sinks: dict[str, Any], routes: dict[str, list[str]], tick: float = 1.0):
        self.sim = sim
        self.sinks = sinks
        self.routes = routes
        self.tick = tick
        self.sent: dict[str, Counter[str]] = {s: Counter() for s in SERVICES}
        self._sent_lock = threading.Lock()
        self._closed = False
        self.auto: list[tuple[str, float, float | None]] = []
        self._stop = threading.Event()
        self._last: datetime | None = None
        self.started_wall: datetime | None = None

    def dispatch(self, lines: list[LogLine]) -> None:
        per_sink: dict[str, list[LogLine]] = defaultdict(list)
        with self._sent_lock:
            for line in lines:
                for name in self.routes.get(line.service, []):
                    per_sink[name].append(line)
                    self.sent[line.service][name] += 1
        for name, batch in per_sink.items():
            try:
                self.sinks[name].write(batch)
            except Exception as exc:  # noqa: BLE001 - a sink must never stop the generator
                log.warning("Sink %s failed: %s", name, exc)

    def tick_once(self, now: datetime | None = None) -> int:
        now = now or utcnow()
        if self._last is None:
            self._last = now
            self.started_wall = now
            self.sim.startup(now)
            for sid, after, duration in self.auto:
                self.sim.schedule(sid, now + timedelta(seconds=after), duration)
            return 0
        if now <= self._last:
            return 0
        lines = self.sim.step(self._last, now)
        self._last = now
        self.dispatch(lines)
        return len(lines)

    def stop(self) -> None:
        self._stop.set()

    def run(self, seconds: float | None = None, report_every: float = 15.0) -> None:
        deadline = time.monotonic() + seconds if seconds else None
        next_report = time.monotonic() + report_every
        self.tick_once()
        try:
            while not self._stop.is_set():
                # Short sleeps keep Ctrl+C responsive on Windows as well.
                wake = time.monotonic() + self.tick
                while not self._stop.is_set() and time.monotonic() < wake:
                    time.sleep(min(0.1, max(0.0, wake - time.monotonic())))
                self.tick_once()
                if time.monotonic() >= next_report:
                    next_report = time.monotonic() + report_every
                    st = self.sim.status()
                    log.info("emitted %s | active: %s | versions: %s",
                             {s: sum(c.values()) for s, c in self.sent.items()},
                             ", ".join(a["id"] for a in st["active_scenarios"]) or "-",
                             ", ".join(f"{k}={v}" for k, v in st["versions"].items()))
                if deadline and time.monotonic() >= deadline:
                    break
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for name, sink in self.sinks.items():
            try:
                sink.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("Closing sink %s failed: %s", name, exc)

    def status(self) -> dict[str, Any]:
        st = self.sim.status()
        st["routes"] = {s: list(v) for s, v in self.routes.items()}
        with self._sent_lock:
            st["emitted"] = {s: {"total": sum(c.values()), "sinks": dict(c)} for s, c in self.sent.items()}
        st["sinks"] = {name: sink.snapshot() for name, sink in self.sinks.items()}
        st["running_since"] = iso(self.started_wall)
        return st


# ---------------------------------------------------------------------------
# Control server
# ---------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server_version = "ela-demo-generator/1.0"
    runner: StreamRunner  # set on the subclass

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet console
        log.debug("control %s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, indent=2, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 65536:
            raise ValueError("body too large")
        data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("body must be a JSON object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/status":
            self._send(200, self.runner.status())
        elif path == "/scenarios":
            self._send(200, [sc.summary() for sc in SCENARIOS.values()])
        elif path in ("/", "/health"):
            self._send(200, {"ok": True, "product": PRODUCT, "component": "demo log generator",
                             "endpoints": ["GET /status", "GET /scenarios", "POST /inject", "POST /reset",
                                           "POST /rate"]})
        else:
            self._send(404, {"ok": False, "error": f"unknown path {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        try:
            body = self._body()
        except (ValueError, UnicodeDecodeError) as exc:
            self._send(400, {"ok": False, "error": f"invalid JSON body: {exc}"})
            return
        try:
            if path == "/inject":
                sid = str(body.get("scenario") or "")
                if sid not in SCENARIOS:
                    self._send(404, {"ok": False, "error": f"unknown scenario {sid!r}", "known": list(SCENARIOS)})
                    return
                duration = body.get("duration_minutes")
                duration = float(duration) if duration not in (None, "") else None
                self._send(200, self.runner.sim.inject(sid, duration_minutes=duration))
            elif path == "/reset":
                self._send(200, self.runner.sim.reset())
            elif path == "/rate":
                self.runner.sim.set_rate(float(body.get("rate")))
                self._send(200, {"ok": True, "rate": self.runner.sim.rate})
            else:
                self._send(404, {"ok": False, "error": f"unknown path {path}"})
        except (TypeError, ValueError) as exc:
            self._send(400, {"ok": False, "error": str(exc)})


class ControlServer:
    """Small JSON API on 127.0.0.1 to drive the demo (inject faults, reset, read status)."""

    def __init__(self, runner: StreamRunner, port: int = 8765, host: str = "127.0.0.1"):
        handler = type("ControlHandler", (_Handler,), {"runner": runner})
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="demo-control", daemon=True)

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "ControlServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_routes(values: list[str] | None) -> dict[str, str]:
    from error_log_analyzer.demo.sinks import canonical_sink

    routes: dict[str, str] = {}
    for item in values or []:
        service, sep, sink = item.partition("=")
        service, sink = service.strip(), sink.strip().lower()
        if not sep or not sink:
            raise ValueError(f"--route expects service=sink, got {item!r}")
        sink = canonical_sink(sink)
        if service not in SERVICES and service not in ("*", "all"):
            raise ValueError(f"unknown service {service!r} in --route (known: {', '.join(SERVICES)})")
        for s in (SERVICES if service in ("*", "all") else [service]):
            routes[s] = sink
    return routes


def parse_auto(text: str | None) -> list[tuple[str, float, float | None]]:
    """``"db-pool-exhaustion@120,log-injection@300:20"`` -> (id, seconds after start, duration minutes)."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        sid, _, rest = part.partition("@")
        after, _, dur = rest.partition(":")
        get_scenario(sid.strip())
        out.append((sid.strip(), float(after or 0), float(dur) if dur else None))
    return out


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m error_log_analyzer.demo.generator",
                                description=f"Synthetic log generator for the {PRODUCT} demo.")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("batch", help="write one log file per app for a past time window")
    b.add_argument("--minutes", type=float, default=90)
    b.add_argument("--end", default="now", help="window end, ISO 8601 UTC (e.g. 2026-12-11T14:32:00Z) or 'now'")
    b.add_argument("--out", default="data/sample_logs", help="output directory")
    b.add_argument("--scenarios", default="", help="comma-separated scenario ids; 'id@minute' sets a start minute")
    b.add_argument("--deploy-at-minute", type=float, default=None,
                   help="minute of the window when deploy-triggered scenarios roll out (default: 2/3 in)")
    b.add_argument("--immediate-at-minute", type=float, default=None,
                   help="start minute for immediate scenarios without '@minute' (default: 1/3 in)")
    b.add_argument("--duration-minutes", type=float, default=None, help="stop scenarios after this long")
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--rate", type=float, default=2.0, help="client requests per second")
    b.add_argument("--env", default=ENV)

    s = sub.add_parser("stream", help="emit logs in real time to files, Splunk HEC, Elasticsearch or Loki")
    s.add_argument("--rate", type=float, default=3.0, help="client requests per second")
    s.add_argument("--file-dir", default="data/live", help="directory for the file sink (one file per app)")
    s.add_argument("--route", action="append", default=[], metavar="SERVICE=SINK",
                   help="send a service to a sink: file, splunk, elasticsearch (es) or loki; repeatable; "
                        "'*=loki' routes every service")
    s.add_argument("--also-file", action="store_true", help="also write every app to the file sink")
    s.add_argument("--control-port", type=int, default=8765, help="control API port on 127.0.0.1 (0 = any free)")
    s.add_argument("--no-control", action="store_true", help="do not start the control API")
    s.add_argument("--auto", default="", help="scheduled injections: 'id@seconds[:duration_minutes],...'")
    s.add_argument("--seconds", type=float, default=None, help="stop after this many seconds (default: run until Ctrl+C)")
    s.add_argument("--tick", type=float, default=1.0, help="seconds between batches")
    s.add_argument("--seed", type=int, default=None)
    s.add_argument("--env", default=ENV)
    s.add_argument("--splunk-url", default=None, help="default $SPLUNK_HEC_URL or https://localhost:8088")
    s.add_argument("--splunk-token", default=None, help="default $SPLUNK_HEC_TOKEN")
    s.add_argument("--splunk-index", default=None, help="default $SPLUNK_INDEX or main")
    s.add_argument("--elastic-url", default=None, help="default $ELASTIC_URL or http://localhost:9200")
    s.add_argument("--elastic-index", default=None, help="default $ELASTIC_INDEX or logs-demo")
    s.add_argument("--elastic-user", default=None, help="default $ELASTIC_USER")
    s.add_argument("--elastic-password", default=None, help="default $ELASTIC_PASSWORD")
    s.add_argument("--elastic-api-key", default=None, help="default $ELASTIC_API_KEY")
    s.add_argument("--loki-url", default=None, help="default $LOKI_URL or http://localhost:3100")

    sub.add_parser("list", help="list the fault scenarios")
    from error_log_analyzer.demo import replay as _replay
    _replay.add_parser(sub)
    return p


def _cmd_batch(args: argparse.Namespace) -> int:
    end = parse_time(args.end)
    scenarios = parse_scenario_list(args.scenarios)
    lines = generate_batch(args.minutes, end, scenarios, deploy_at_minute=args.deploy_at_minute,
                           immediate_at_minute=args.immediate_at_minute, duration_minutes=args.duration_minutes,
                           seed=args.seed, rate=args.rate, env=args.env)
    summary = write_batch(lines, args.out)
    start = end - timedelta(minutes=args.minutes)
    print(f"Window {iso(start)} .. {iso(end)}, seed {args.seed}, rate {args.rate}/s, "
          f"scenarios: {', '.join(s for s, _ in scenarios) or 'none'}")
    for service, info in summary.items():
        print(f"  {info['file']}: {info['records']} records, {info['bytes'] / 1e6:.2f} MB, levels {info['levels']}")
    return 0


def _cmd_stream(args: argparse.Namespace) -> int:
    from error_log_analyzer.demo.sinks import build_sink

    routes_single = parse_routes(args.route)
    routes: dict[str, list[str]] = {}
    for service in SERVICES:
        targets = [routes_single[service]] if service in routes_single else ([] if routes_single else ["file"])
        if args.also_file and "file" not in targets:
            targets.append("file")
        routes[service] = targets
    overrides = {k: v for k, v in vars(args).items() if k.startswith(("splunk_", "elastic_", "loki_")) and v}
    sinks = {}
    for name in sorted({n for targets in routes.values() for n in targets}):
        sinks[name] = build_sink(name, file_dir=args.file_dir, overrides=overrides)
    sim = Simulator(rate=args.rate, seed=args.seed, env=args.env)
    runner = StreamRunner(sim, sinks, routes, tick=args.tick)
    runner.auto = parse_auto(args.auto)
    control = None
    if not args.no_control:
        control = ControlServer(runner, port=args.control_port).start()
    print(f"{PRODUCT} demo generator: {args.rate} requests/s, env {args.env}")
    for service, targets in routes.items():
        print(f"  {service:14s} -> {', '.join(sinks[t].describe() for t in targets)}")
    if control:
        print(f"  control API: {control.url}  (GET /status, GET /scenarios, POST /inject, POST /reset)")
    for sid, after, dur in runner.auto:
        print(f"  auto: {sid} after {after:.0f}s" + (f" for {dur:g} min" if dur else ""))
    print("Press Ctrl+C to stop.")

    def _terminate(signum: int, frame: Any) -> None:
        runner.stop()
    try:
        signal.signal(signal.SIGTERM, _terminate)
    except (ValueError, OSError, AttributeError):
        pass
    try:
        runner.run(seconds=args.seconds)
    except KeyboardInterrupt:
        runner.stop()
        print("\nStopped (Ctrl+C).")
    finally:
        runner.close()
        if control:
            control.stop()
    totals = runner.status()["emitted"]
    print(f"Lines sent per app and sink: {json.dumps(totals)}")
    for name, sink in sinks.items():
        print(f"  {name}: {json.dumps(sink.snapshot())}")
    return 0


def _cmd_list() -> int:
    for sc in SCENARIOS.values():
        trig = f"deploy {sc.service} {sc.target_version}" if sc.trigger == "deploy" else "immediate"
        print(f"{sc.id:24s} {sc.service:14s} {sc.category:32s} {trig:28s} KB={','.join(sc.kb_ids) or '-'} "
              f"INC={','.join(sc.incident_ids) or '-'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.command == "batch":
            return _cmd_batch(args)
        if args.command == "stream":
            return _cmd_stream(args)
        if args.command == "replay":
            from error_log_analyzer.demo import replay as _replay
            return _replay.run(args)
        return _cmd_list()
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
