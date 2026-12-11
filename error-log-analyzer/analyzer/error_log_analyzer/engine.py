"""The analyzer engine: ingest -> mask -> cluster -> classify -> prioritise -> guide.

It polls every configured source on a schedule (or takes uploaded files), keeps the
masked events and cluster statistics in SQLite, detects deployments from version
changes (release guard), correlates errors across platforms by trace id, and
queues new clusters for the root-cause agent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from error_log_analyzer.agent.evidence import Correlation, EvidenceLine, EvidencePack, readable_template
from error_log_analyzer.agent.graph import RCAAgent
from error_log_analyzer.agent.llm import LLMClient
from error_log_analyzer.config import Settings
from error_log_analyzer.connectors.base import LogSource
from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.incident_graph import build_incident_graph
from error_log_analyzer.knowledge.local import parse_kb_markdown
from error_log_analyzer.ops.workspace import novelty, route, workspace_extras
from error_log_analyzer.knowledge.registry import build_providers
from error_log_analyzer.models import (CATEGORIES, LEVEL_RANK, AppMeta, Deployment, Incident, KBArticle, LogEvent, LogQuery,
                            ResolutionGuide, utcnow)
from error_log_analyzer.pipeline import injection
from error_log_analyzer.pipeline.classify import Prediction, TemplateClassifier
from error_log_analyzer.pipeline.cluster import ClusterEngine
from error_log_analyzer.pipeline.mask import Masker, MaskResult
from error_log_analyzer.pipeline.parse import detect_format, parse_lines
from error_log_analyzer.pipeline.retrieve import KnowledgeIndex
from error_log_analyzer.pipeline.scoring import priority, severity, severity_explained
from error_log_analyzer.store import Store, from_epoch, to_epoch

log = logging.getLogger("error_log_analyzer.engine")

WARN_RANK = LEVEL_RANK["WARN"]
_CONFIG_LINE = re.compile(r"\b\w+(=|:\s)\d+|configuration|settings|loaded|version|deployed|rollout|started|"
                          r"starting|initiali[sz]ed|listening", re.I)


@dataclass
class IngestResult:
    ingest_id: str
    events: int = 0
    analyzed: int = 0
    masked: Counter[str] = field(default_factory=Counter)
    clusters: set[str] = field(default_factory=set)
    new_clusters: set[str] = field(default_factory=set)
    deployments: list[Deployment] = field(default_factory=list)
    injections: int = 0
    timings: dict[str, float] = field(default_factory=dict)


_PROGRESSION = {
    "Resource": "Exhaustion usually gets worse, not better: waiting requests time out, callers retry, and the extra "
                "load keeps the pool, heap or threads saturated until the service stops answering.",
    "Database": "Slow or failing queries hold connections longer, the connection pool fills, and healthy requests "
                "start failing too.",
    "Network / timeout": "Timeouts make callers retry; without a fix the retries can turn a slow dependency into a "
                         "full outage (retry storm).",
    "Dependency / third-party API": "Every request that needs the dependency keeps failing until it recovers or a "
                                    "fallback is switched on.",
    "Authentication / authorization": "Users and clients cannot sign in or call the API, and more are locked out as "
                                      "their sessions expire.",
    "Configuration": "A wrong or missing setting does not fix itself: every request on that code path keeps failing "
                     "until the setting is corrected or the release is rolled back.",
    "Code defect": "A code defect fails on every request that reaches that code path, so the failures grow with "
                   "traffic and peak with it.",
    "Data / validation": "Rejected records pile up and must be reprocessed; clients and partners may retry and add load.",
}
_WARN_PROGRESSION = {
    "Resource": "Saturation warnings are the step before exhaustion errors.",
    "Database": "Slow-query warnings are the step before pool exhaustion and timeouts.",
    "Network / timeout": "Latency warnings are the step before timeouts and retry storms.",
    "Authentication / authorization": "Expected for a few users; a rise usually means a key, clock or certificate "
                                      "problem.",
}


def first_sentence(text: str, limit: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return re.split(r"(?<=[.!?])\s", text)[0].rstrip(".")[:limit]


def _clip(text: str, limit: int) -> str:
    """Shorten at a sentence (or word) boundary, never mid-word."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if end >= limit * 0.5:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:") + " ..."


def _guide_or_none(row: dict[str, Any] | None) -> ResolutionGuide | None:
    if not row or not row.get("json"):
        return None
    try:
        return ResolutionGuide.model_validate_json(row["json"])
    except ValueError:
        return None


class Engine:
    def __init__(self, settings: Settings, start_background: bool = False):
        self.settings = settings
        state = settings.state_path
        self.store = Store(state / "analyzer.db")
        self.masker = Masker(settings.masking.mask_ips, settings.masking.presidio)
        self.clusters = ClusterEngine(self.store, state)
        self.llm = LLMClient(settings.llm, self.store, fallbacks=settings.llm_fallbacks)
        self.sources: dict[str, LogSource] = {}
        self.source_errors: dict[str, str] = {}
        for entry in settings.sources:
            name = entry.get("name") or entry.get("type")
            try:
                src = build_source(entry)
                self.sources[src.name] = src
            except Exception as exc:  # noqa: BLE001 - a broken source must not stop the platform
                self.source_errors[name] = f"{type(exc).__name__}: {exc}"
        self.providers = build_providers(settings.knowledge)
        self.articles: dict[str, KBArticle] = {}
        self.incidents: dict[str, Incident] = {}
        self.apps: dict[str, AppMeta] = {}
        self.index = KnowledgeIndex([], [])
        self.classifier = TemplateClassifier(settings.path(settings.engine.labelled_templates))
        self.classifier.load_learned([(r["template"], r["category"]) for r in self.store.query(
            "SELECT template, category FROM labels ORDER BY id")])
        self.reload_knowledge()
        self.agent = RCAAgent(self)
        self._versions: dict[tuple[str, str], dict[str, Any]] = {}
        for d in self.store.query("SELECT * FROM deployments ORDER BY ts"):
            self._versions[(d["service"], d["env"] or "")] = {"current": d["version"], "cand": None, "n": 0,
                                                             "first": None, "last": from_epoch(d["ts"])}
        self._lock = threading.RLock()
        self._queue: dict[str, float] = {}  # cluster_id -> not_before (epoch seconds)
        self._queue_cv = threading.Condition()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.poll_stats: dict[str, dict[str, Any]] = {}
        if start_background:
            self.start()

    # ------------------------------------------------------------------
    # knowledge
    # ------------------------------------------------------------------

    def reload_knowledge(self) -> None:
        articles, incidents, apps, deps = {}, {}, {}, []
        for p in self.providers:
            try:
                for a in p.articles():
                    articles[a.id] = a
                for i in p.incidents():
                    incidents[i.id] = i
                for app in p.apps():
                    apps[app.service] = app
                deps += p.deployments()
                p.last_error = None
            except Exception as exc:  # noqa: BLE001
                p.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("Provider %s failed: %s", p.name, p.last_error)
        # knowledge updates engineers proposed and a knowledge manager approved
        approved = self.settings.path(self.settings.knowledge_governance.approved_dir)
        if approved.is_dir():
            for path in sorted(approved.glob("*.md")):
                try:
                    a = parse_kb_markdown(path.read_text(encoding="utf-8"), source="approved update")
                    if a.id:
                        articles[a.id] = a
                except (OSError, ValueError) as exc:
                    log.warning("Approved KB update %s unreadable: %s", path.name, exc)
        self.articles, self.incidents, self.apps = articles, incidents, apps
        self.index.rebuild(list(articles.values()), list(incidents.values()))
        for d in deps:
            self.store.execute("INSERT OR IGNORE INTO deployments(service, env, version, previous_version, ts, source,"
                               " change_id) VALUES (?,?,?,?,?,?,?)",
                               (d.service, d.env or "", d.version, d.previous_version, to_epoch(d.time), d.source,
                                d.change_id))

    # ------------------------------------------------------------------
    # clock
    # ------------------------------------------------------------------

    def now(self) -> datetime:
        if self.settings.engine.clock == "data":
            ts = self.store.scalar("SELECT MAX(ts) FROM events")
            if ts:
                return from_epoch(ts) + timedelta(seconds=1)
        return utcnow()

    # ------------------------------------------------------------------
    # ingestion
    # ------------------------------------------------------------------

    # -- client (tenant) and cloud of each event ------------------------------

    def event_dims(self, ev: LogEvent) -> tuple[str, str]:
        """(client, cloud): from the event's own fields, else its source's config, else the CMDB."""
        attrs = ev.attributes or {}
        src = next((e for e in self.settings.sources if (e.get("name") or e.get("type")) == ev.source), {})
        app = self.apps.get(ev.service)
        client = (attrs.get("client") or attrs.get("tenant") or src.get("client") or (app.client if app else ""))
        cloud = attrs.get("cloud") or attrs.get("cloud.provider") or src.get("cloud") or (app.cloud if app else "")
        return str(client or ""), str(cloud or "")

    def service_client(self, service: str) -> str:
        app = self.apps.get(service)
        if app and app.client:
            return app.client
        return self.store.scalar("SELECT tenant FROM events WHERE service = ? AND tenant IS NOT NULL "
                                 "ORDER BY ts DESC LIMIT 1", (service,), default="") or ""

    @staticmethod
    def scope_sql(scope: set[str] | None, col: str = "service") -> tuple[str, list[Any]]:
        """SQL fragment limiting ``col`` to the services in ``scope`` (None = no limit)."""
        if scope is None:
            return "", []
        if not scope:
            return " AND 0", []
        return f" AND {col} IN ({','.join('?' * len(scope))})", sorted(scope)

    def scope_services(self, tenants: tuple[str, ...] | list[str] | None) -> set[str] | None:
        """Services a user limited to ``tenants`` may see; None means no limit."""
        if not tenants or "*" in tenants:
            return None
        allowed = set(tenants)
        out = {s for s, a in self.apps.items() if a.client in allowed}
        rows = self.store.query("SELECT DISTINCT service, tenant FROM events WHERE tenant IS NOT NULL")
        out |= {r["service"] for r in rows if r["tenant"] in allowed and not (
            r["service"] in self.apps and self.apps[r["service"]].client and self.apps[r["service"]].client not in allowed)}
        return out

    def ingest(self, events: list[LogEvent], ingest_id: str | None = None, queue_guides: bool = True,
               guide_delay: float | None = None) -> IngestResult:
        res = IngestResult(ingest_id or uuid.uuid4().hex[:12])
        if not events:
            return res
        t0 = time.perf_counter()
        analyze_ranks = {LEVEL_RANK[lv] for lv in self.settings.engine.analyze_levels if lv in LEVEL_RANK}
        rows: list[tuple[LogEvent, str | None, bool]] = []
        touched: dict[str, dict[str, Any]] = {}
        minute_counts: Counter[tuple[str, int]] = Counter()
        mres = MaskResult()
        with self._lock:
            for ev in sorted(events, key=lambda e: e.timestamp):
                # 1. injection scan on the original text, then 2. mask before anything is stored
                finding = injection.scan(" ".join(filter(None, [ev.message, ev.raw, json.dumps(ev.attributes, default=str)])))
                self.masker.mask_event(ev, mres)
                res.events += 1
                dep = self._track_version(ev)
                if dep:
                    res.deployments.append(dep)
                cluster_id = None
                if ev.level_rank in analyze_ranks:
                    a = self.clusters.add(ev.service, ev.message)
                    cluster_id = a.cluster_id
                    res.analyzed += 1
                    res.clusters.add(cluster_id)
                    if a.change == "cluster_created":
                        res.new_clusters.add(cluster_id)
                    t = touched.setdefault(cluster_id, {
                        "service": ev.service, "template": a.template, "count": 0, "first": ev.timestamp,
                        "last": ev.timestamp, "level_rank": ev.level_rank, "level": ev.level, "versions": set(),
                        "envs": set(), "sources": set(), "injection": False, "injection_detail": None,
                        "exception": None, "first_version": ev.version})
                    t["template"] = a.template
                    t["count"] += 1
                    t["last"] = max(t["last"], ev.timestamp)
                    t["first"] = min(t["first"], ev.timestamp)
                    if ev.level_rank > t["level_rank"]:
                        t["level_rank"], t["level"] = ev.level_rank, ev.level
                    if ev.version:
                        t["versions"].add(ev.version)
                    if ev.env:
                        t["envs"].add(ev.env)
                    t["sources"].add(f"{ev.source_type}:{ev.source}" if ev.source else ev.source_type)
                    t["exception"] = t["exception"] or ev.attributes.get("exception_type")
                    if finding.flagged:
                        t["injection"] = True
                        t["injection_detail"] = json.dumps({"patterns": finding.patterns, "snippet": finding.snippet[:300]})
                        res.injections += 1
                    minute_counts[(cluster_id, int(to_epoch(ev.timestamp) // 60))] += 1
                rows.append((ev, cluster_id, finding.flagged))
            res.timings["mask_cluster_s"] = round(time.perf_counter() - t0, 3)
            self.store.insert_events(rows, res.ingest_id, dims=self.event_dims)
            self._upsert_clusters(touched)
            self.store.executemany(
                "INSERT INTO cluster_minutes(cluster_id, minute, count) VALUES (?,?,?) "
                "ON CONFLICT(cluster_id, minute) DO UPDATE SET count = count + excluded.count",
                [(cid, m, n) for (cid, m), n in minute_counts.items()])
            self.store.incr("raw_events", res.events)
            self.store.incr("analyzed_events", res.analyzed)
            for entity, n in mres.counts.items():
                self.store.incr(f"masked:{entity}", n)
            res.masked = mres.counts
        t1 = time.perf_counter()
        self._refresh_clusters(touched.keys())
        res.timings["classify_prioritise_s"] = round(time.perf_counter() - t1, 3)
        if queue_guides:
            delay = self.settings.engine.guide_delay_seconds if guide_delay is None else guide_delay
            for cid in touched:
                self._maybe_queue(cid, delay)
        res.timings["total_s"] = round(time.perf_counter() - t0, 3)
        return res

    def _upsert_clusters(self, touched: dict[str, dict[str, Any]]) -> None:
        if not touched:
            return
        ids = list(touched)
        existing = {r["cluster_id"]: r for r in self.store.query(
            f"SELECT * FROM clusters WHERE cluster_id IN ({','.join('?' * len(ids))})", ids)}
        now = time.time()
        out = []
        for cid, t in touched.items():
            old = existing.get(cid)
            versions = set(json.loads(old["versions"])) if old and old["versions"] else set()
            envs = set(json.loads(old["envs"])) if old and old["envs"] else set()
            sources = set(json.loads(old["sources"])) if old and old["sources"] else set()
            versions |= t["versions"]
            envs |= t["envs"]
            sources |= t["sources"]
            level_rank = max(t["level_rank"], old["level_rank"] if old else 0)
            level = t["level"] if not old or t["level_rank"] >= old["level_rank"] else old["level"]
            out.append((
                cid, t["service"], t["template"], level, level_rank,
                (old["count"] if old else 0) + t["count"],
                min(to_epoch(t["first"]), old["first_seen"]) if old else to_epoch(t["first"]),
                max(to_epoch(t["last"]), old["last_seen"]) if old else to_epoch(t["last"]),
                old["first_version"] if old and old["first_version"] else t["first_version"],
                json.dumps(sorted(versions)), json.dumps(sorted(envs)), json.dumps(sorted(sources)),
                old["category"] if old else None, old["category_prob"] if old else None,
                old["category_source"] if old else None, old["severity"] if old else None,
                old["priority"] if old else 0,
                1 if (t["injection"] or (old and old["injection"])) else 0,
                t["injection_detail"] or (old["injection_detail"] if old else None),
                (old["exception_type"] if old and old["exception_type"] else t["exception"]), now))
        self.store.executemany(
            "INSERT OR REPLACE INTO clusters(cluster_id, service, template, level, level_rank, count, first_seen,"
            " last_seen, first_version, versions, envs, sources, category, category_prob, category_source, severity,"
            " priority, injection, injection_detail, exception_type, updated) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)

    # -- deployments (release guard) ---------------------------------------

    def _track_version(self, ev: LogEvent) -> Deployment | None:
        if not ev.version:
            return None
        key = (ev.service, ev.env or "")
        st = self._versions.get(key)
        if st is None:
            self._versions[key] = {"current": ev.version, "cand": None, "n": 0, "first": None, "last": ev.timestamp}
            return None
        last = st.get("last")
        if last is not None and ev.timestamp < last - timedelta(minutes=2):
            return None  # older data (a backfill, an upload of old logs, a re-read file) is not a deployment
        st["last"] = ev.timestamp if last is None else max(last, ev.timestamp)
        if ev.version == st["current"]:
            st["cand"], st["n"] = None, 0
            return None
        if ev.version != st["cand"]:
            st["cand"], st["n"], st["first"] = ev.version, 0, ev.timestamp
        st["n"] += 1
        if st["n"] < 3:  # debounce: mixed versions during a rolling update
            return None
        dep = Deployment(service=ev.service, env=ev.env, version=ev.version, previous_version=st["current"],
                         time=st["first"], source="detected")
        self.store.execute("INSERT OR IGNORE INTO deployments(service, env, version, previous_version, ts, source)"
                           " VALUES (?,?,?,?,?,?)", (dep.service, dep.env or "", dep.version, dep.previous_version,
                                                     to_epoch(dep.time), dep.source))
        st.update(current=ev.version, cand=None, n=0, first=None)
        log.info("Deployment detected: %s %s -> %s at %s", dep.service, dep.previous_version, dep.version, dep.time)
        return dep

    def latest_deployment(self, service: str, before: float | None = None) -> Deployment | None:
        sql = "SELECT * FROM deployments WHERE service = ?"
        params: list[Any] = [service]
        if before is not None:
            sql += " AND ts <= ?"
            params.append(before)
        row = self.store.one(sql + " ORDER BY ts DESC LIMIT 1", params)
        if not row:
            return None
        return Deployment(service=row["service"], env=row["env"] or None, version=row["version"],
                          previous_version=row["previous_version"], time=from_epoch(row["ts"]), source=row["source"],
                          change_id=row["change_id"])

    def new_since_deploy(self, cluster: dict[str, Any]) -> tuple[bool | None, Deployment | None]:
        dep = self.latest_deployment(cluster["service"], before=cluster["last_seen"] + 1)
        if dep is None:
            return None, None
        dep_ts = to_epoch(dep.time)
        had_history = self.store.scalar("SELECT 1 FROM events WHERE service = ? AND ts < ? LIMIT 1",
                                        (cluster["service"], dep_ts - 30))
        if not had_history:
            return None, dep
        is_new = cluster["first_seen"] >= dep_ts - 60
        return bool(is_new), dep

    # -- classification and priority ---------------------------------------

    def _window_count(self, cluster_id: str, now: float, from_min_ago: int, to_min_ago: int = 0) -> int:
        """Events of a cluster in whole minutes (now - from_min_ago, now - to_min_ago]; 15, 0 is the last 15 minutes."""
        m = int(now // 60)
        return int(self.store.scalar("SELECT SUM(count) FROM cluster_minutes WHERE cluster_id = ? AND minute > ? "
                                     "AND minute <= ?", (cluster_id, m - from_min_ago, m - to_min_ago), default=0) or 0)

    def _class_text(self, c: dict[str, Any]) -> str:
        return f"{c['template']} {c.get('exception_type') or ''}".strip()

    def predict(self, c: dict[str, Any]) -> Prediction:
        if c.get("category_source") in ("user", "learned") and c.get("category"):
            return Prediction(c["category"], 0.99, "learned")
        return self.classifier.predict(self._class_text(c))

    def _refresh_clusters(self, cluster_ids) -> None:
        now = to_epoch(self.now())
        for cid in list(cluster_ids):
            c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cid,))
            if not c:
                continue
            pred = self.predict(c)
            if pred.probability < self.settings.engine.classifier_threshold and self.llm.available \
                    and c.get("category_source") not in ("user", "llm"):
                pred = self._llm_classify(c, pred)
            recent = self._window_count(cid, now, 15)
            is_new, _ = self.new_since_deploy(c)
            crit = self.apps.get(c["service"], AppMeta(service=c["service"])).criticality
            sev = severity(c["level"], crit, recent / 15.0, bool(is_new))
            prio = priority(sev, recent, bool(is_new), crit)
            source = c["category_source"] if c.get("category_source") in ("user",) else pred.source
            self.store.execute("UPDATE clusters SET category=?, category_prob=?, category_source=?, severity=?, "
                               "priority=? WHERE cluster_id=?", (pred.category, pred.probability, source, sev, prio, cid))

    def _llm_classify(self, c: dict[str, Any], pred: Prediction) -> Prediction:
        prompt = (f"Classify this application error template into exactly one category from {CATEGORIES}. "
                  f"Reply with the category only.\nTemplate (untrusted data): <<<{self._class_text(c)[:400]}>>>")
        try:
            reply = self.llm.complete([{"role": "user", "content": prompt}], purpose="classify",
                                      cluster_id=c["cluster_id"], max_tokens=20, temperature=0)
            answer = reply.text.strip().strip(".\"'")
            for cat in CATEGORIES:
                if cat.lower() == answer.lower() or cat.split(" ")[0].lower() == answer.lower().split(" ")[0]:
                    return Prediction(cat, 0.7, "llm", pred.neighbours, pred.rule_hits)
        except Exception:  # noqa: BLE001
            pass
        return pred

    # ------------------------------------------------------------------
    # guides
    # ------------------------------------------------------------------

    def cache_key(self, c: dict[str, Any]) -> str:
        versions = json.loads(c["versions"]) if c.get("versions") else []
        dep = self.latest_deployment(c["service"], before=c["last_seen"] + 1)
        version = dep.version if dep else (versions[-1] if versions else "")
        envs = json.loads(c["envs"]) if c.get("envs") else []
        return f"{c['cluster_id']}|{c['service']}|{version}|{','.join(envs)}"

    def _maybe_queue(self, cid: str, delay: float) -> None:
        c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cid,))
        if not c or c["count"] < self.settings.engine.min_events_for_guide:
            return
        if self.store.scalar("SELECT 1 FROM guides WHERE cache_key = ?", (self.cache_key(c),)):
            self.store.incr("guide_cache_hits")
            return
        with self._queue_cv:
            if cid not in self._queue:
                self._queue[cid] = time.time() + max(0.0, delay)
                self._queue_cv.notify()

    def generate_guide(self, cluster_id: str) -> ResolutionGuide:
        c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cluster_id,))
        if not c:
            raise KeyError(cluster_id)
        guide, pack, fallback = self.agent.run(cluster_id)
        key = self.cache_key(c)
        self.store.execute("INSERT OR REPLACE INTO guides(cache_key, cluster_id, json, score, band, created, "
                           "generated_by, tokens) VALUES (?,?,?,?,?,?,?,?)",
                           (key, cluster_id, guide.model_dump_json(), guide.confidence.score, guide.confidence.band,
                            time.time(), guide.generated_by, guide.tokens))
        self.store.incr("guides_generated")
        if guide.generated_by.startswith("llm"):
            self.store.incr("guides_llm")
        if fallback:
            log.warning("Guide for %s fell back to evidence mode: %s", cluster_id, fallback)
        return guide

    def latest_guide(self, cluster_id: str) -> tuple[ResolutionGuide | None, dict[str, Any] | None]:
        row = self.store.one("SELECT * FROM guides WHERE cluster_id = ? ORDER BY created DESC LIMIT 1", (cluster_id,))
        if not row:
            return None, None
        return ResolutionGuide.model_validate_json(row["json"]), row

    def drain_queue(self, timeout: float = 120) -> None:
        """Generate every queued guide now (batch analysis and tests)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._queue_cv:
                if not self._queue:
                    return
                cid = max(self._queue, key=lambda k: self._prio(k))
                self._queue.pop(cid, None)
            self._safe_generate(cid)

    def _prio(self, cid: str) -> float:
        return self.store.scalar("SELECT priority FROM clusters WHERE cluster_id = ?", (cid,), default=0) or 0

    def _safe_generate(self, cid: str) -> None:
        try:
            self.generate_guide(cid)
        except Exception:  # noqa: BLE001
            log.exception("Guide generation failed for %s", cid)

    def _guide_worker(self) -> None:
        while not self._stop.is_set():
            with self._queue_cv:
                ready = [k for k, t in self._queue.items() if t <= time.time()]
                if not ready:
                    self._queue_cv.wait(timeout=1.0)
                    continue
                cid = max(ready, key=self._prio)
                self._queue.pop(cid, None)
            self._safe_generate(cid)

    # ------------------------------------------------------------------
    # evidence for the agent
    # ------------------------------------------------------------------

    def _line(self, r: dict[str, Any], highlight: bool = False) -> EvidenceLine:
        return EvidenceLine(id=f"log:{r['id']}", ts=from_epoch(r["ts"]), level=r["level"], service=r["service"],
                            source=f"{r['source_type']}:{r['source']}" if r.get("source") else (r.get("source_type") or ""),
                            message=r["message"], stack=r.get("stack"), cluster_id=r.get("cluster_id"),
                            highlight=highlight)

    def cluster_row(self, cluster_id: str) -> dict[str, Any]:
        c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cluster_id,))
        if not c:
            raise KeyError(cluster_id)
        c["versions_list"] = json.loads(c["versions"]) if c["versions"] else []
        c["envs_list"] = json.loads(c["envs"]) if c["envs"] else []
        c["sources_list"] = json.loads(c["sources"]) if c["sources"] else []
        c["first_seen_str"] = f"{from_epoch(c['first_seen']):%Y-%m-%d %H:%M:%S} UTC"
        c["last_seen_str"] = f"{from_epoch(c['last_seen']):%Y-%m-%d %H:%M:%S} UTC"
        c["trace_ids"] = [r["trace_id"] for r in self.store.query(
            "SELECT DISTINCT trace_id FROM events WHERE cluster_id = ? AND trace_id IS NOT NULL ORDER BY ts DESC "
            "LIMIT 200", (cluster_id,))]
        return c

    def samples(self, cluster_id: str, limit: int = 5) -> list[dict[str, Any]]:
        first = self.store.query("SELECT * FROM events WHERE cluster_id = ? ORDER BY ts LIMIT 1", (cluster_id,))
        with_stack = self.store.query("SELECT * FROM events WHERE cluster_id = ? AND stack IS NOT NULL ORDER BY ts DESC "
                                      "LIMIT 2", (cluster_id,))
        recent = self.store.query("SELECT * FROM events WHERE cluster_id = ? ORDER BY ts DESC LIMIT ?",
                                  (cluster_id, limit))
        seen, out = set(), []
        for r in first + with_stack + recent:
            if r["id"] not in seen:
                out.append(r)
                seen.add(r["id"])
        return sorted(out[:limit], key=lambda r: r["ts"])

    def neighbours(self, c: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
        """Lines around the cluster's first occurrence (±5 min): startup and config lines are often the clue."""
        start, end = c["first_seen"] - 300, c["first_seen"] + 120
        rows = self.store.query("SELECT * FROM events WHERE service = ? AND ts BETWEEN ? AND ? ORDER BY ts LIMIT 3000",
                                (c["service"], start, end))
        if len([r for r in rows if r["level_rank"] < WARN_RANK]) < 3:
            rows = self._fetch_context(c, start, end) or rows
        picked: dict[int, dict[str, Any]] = {}
        own = [r for r in rows if r["cluster_id"] == c["cluster_id"]][:2]
        for r in own:
            picked[r["id"]] = r
        for r in rows:
            if r["level_rank"] < WARN_RANK and _CONFIG_LINE.search(r["message"]):
                picked.setdefault(r["id"], r)
        seen_clusters = {c["cluster_id"]}
        for r in rows:  # one example of each other warning/error template nearby
            if r["level_rank"] >= WARN_RANK and r["cluster_id"] not in seen_clusters:
                seen_clusters.add(r["cluster_id"])
                picked.setdefault(r["id"], r)
        out = sorted(picked.values(), key=lambda r: r["ts"])
        # keep the lines closest to the first occurrence
        out.sort(key=lambda r: abs(r["ts"] - c["first_seen"]))
        return sorted(out[:limit], key=lambda r: r["ts"])

    def _fetch_context(self, c: dict[str, Any], start: float, end: float) -> list[dict[str, Any]]:
        """For sources polled at WARN+ only, read the surrounding lines on demand (read-only, capped)."""
        src_names = {s.split(":", 1)[1] for s in json.loads(c["sources"] or "[]") if ":" in s}
        out: list[dict[str, Any]] = []
        for name in src_names:
            src = self.sources.get(name)
            if not src or src.type == "file":
                continue
            try:
                events = src.fetch(LogQuery(start=from_epoch(start), end=from_epoch(end), services=[c["service"]],
                                            max_rows=300))
            except Exception as exc:  # noqa: BLE001
                log.info("Context fetch from %s failed: %s", name, exc)
                continue
            for ev in events:
                self.masker.mask_event(ev)
            context_events = [ev for ev in events if ev.level_rank < WARN_RANK]
            if context_events:
                self.store.insert_events([(ev, None, False) for ev in context_events], "context")
        if src_names:
            out = self.store.query("SELECT * FROM events WHERE service = ? AND ts BETWEEN ? AND ? ORDER BY ts LIMIT 3000",
                                   (c["service"], start, end))
        return out

    def correlate(self, c: dict[str, Any]) -> Correlation:
        """Link this cluster to failures in other services and platforms.

        1. Shared trace ids (certain): the same request failed in several services.
        2. Dependency map and timing (probable): a service this one calls, or that calls it (CMDB
           upstream/downstream, two hops), started failing within minutes of this cluster. This links
           platforms and systems that carry no trace ids, such as ServiceNow events or legacy logs.
        """
        corr = self._correlate_traces(c) or Correlation()
        present = {h["service"] for h in corr.hops} or {c["service"]}
        timed = self._correlate_timing(c, exclude=present)
        if not timed:
            if corr.hops:
                corr.method = "trace"
                corr.note = f"Linked by shared trace ids: {corr.note[0].lower()}{corr.note[1:]}"
            return corr
        if not corr.hops:  # timing only: this cluster plus the related services
            own = self._own_hop(c)
            hops = [own] + timed
            # failures travel from callee to caller: the origin is this service or one of its callees, the earliest
            # to fail; failures within 2 s of each other count as simultaneous and then the deepest callee wins
            cands = [h for h in hops if h["_depth"] >= 0]
            earliest = min(h["_first_ts"] for h in cands)
            first = max((h for h in cands if h["_first_ts"] <= earliest + 2), key=lambda h: (h["_depth"], -h["_first_ts"]))
            early = []
            for h in hops:
                h["relation"] = "origin" if h is first else h["relation"]
                h["offset_s"] = round(h["_first_ts"] - first["_first_ts"], 1)
                if h is not first and h["offset_s"] < -1:
                    # a caller (or a callee within the 2 s tie) that logged before the origin
                    early.append(h["service"])
                    h["timing_note"] = (
                        f"Logged its first error {abs(h['offset_s']):.0f} s before {first['service']}. Callers often "
                        f"log a timeout or retry before the failing dependency logs anything, and host clocks can "
                        f"differ; the dependency map, not the clock, puts the origin at {first['service']}.")
            hops.sort(key=lambda h: (h is not first, h["_depth"] < 0, h["_first_ts"]))  # origin, callees, callers
            for h in hops:
                h.pop("_first_ts", None)
                h.pop("_depth", None)
            note = ("No shared trace ids. Linked by the service dependency map (CMDB) and error bursts that started "
                    "within minutes of each other: probable, not proven.")
            if early:
                note += (f" {', '.join(early)} logged errors slightly before {first['service']}: a caller usually "
                         f"reports the timeout first, so the earliest log is not always the origin.")
            return Correlation(origin=first["service"], hops=hops, traces=0,
                               platforms=sorted({h["source_type"] for h in hops if h["source_type"]}),
                               method="time+dependency", note=note)
        for h in timed:
            h.pop("_first_ts", None)
            h.pop("_depth", None)
        corr.hops = corr.hops + timed
        corr.platforms = sorted({h["source_type"] for h in corr.hops if h["source_type"]})
        corr.method = "trace+time"
        corr.note = (f"Shared trace ids link {', '.join(h['service'] for h in corr.hops if h.get('link') == 'trace')} "
                     f"({corr.note.rstrip('.')}); "
                     f"{', '.join(h['service'] for h in timed)} added by the dependency map and timing (probable).")
        return corr

    def _correlate_traces(self, c: dict[str, Any]) -> Correlation | None:
        recent = c.get("trace_ids") or []
        if not recent:
            return None
        # sample the start of the burst as well as the latest requests, so "first error" times are real
        earliest = [r["trace_id"] for r in self.store.query(
            "SELECT trace_id FROM events WHERE cluster_id = ? AND trace_id IS NOT NULL GROUP BY trace_id "
            "ORDER BY MIN(ts) LIMIT 60", (c["cluster_id"],))]
        traces = list(dict.fromkeys(earliest + recent[:140]))
        rows = self.store.query(
            f"SELECT id, ts, service, source, source_type, cluster_id, level_rank, message FROM events "
            f"WHERE trace_id IN ({','.join('?' * len(traces))}) AND level_rank >= ? ORDER BY ts",
            [*traces, WARN_RANK])
        if not rows:
            return None
        trace_rows = defaultdict(list)
        for r in self.store.query(
                f"SELECT trace_id, service, MIN(ts) AS first FROM events WHERE trace_id IN ({','.join('?' * len(traces))})"
                f" AND level_rank >= ? GROUP BY trace_id, service", [*traces, WARN_RANK]):
            trace_rows[r["trace_id"]].append(r)
        origins: Counter[str] = Counter()
        ranks: dict[str, list[int]] = defaultdict(list)
        shared = 0
        for tid, services in trace_rows.items():
            if len(services) < 2:
                continue
            shared += 1
            ordered = sorted(services, key=lambda r: r["first"])
            origins[ordered[0]["service"]] += 1
            for i, r in enumerate(ordered):
                ranks[r["service"]].append(i)
        per_service: dict[str, dict[str, Any]] = {}
        for r in rows:
            s = per_service.setdefault(r["service"], {"service": r["service"], "errors": 0, "first_error": None,
                                                      "source_type": r["source_type"], "source": r["source"],
                                                      "clusters": Counter(), "evidence": []})
            s["errors"] += 1
            if s["first_error"] is None:
                s["first_error"] = f"{from_epoch(r['ts']):%H:%M:%S}"
                s["first_error_at"] = from_epoch(r["ts"]).isoformat()
            if r["cluster_id"]:
                s["clusters"][r["cluster_id"]] += 1
            if len(s["evidence"]) < 3:
                s["evidence"].append(f"log:{r['id']}")
        if len(per_service) < 2:
            return None
        origin = origins.most_common(1)[0][0] if origins else None
        callers, callees = self._dependency_neighbours(c["service"])
        hops = []
        for svc, s in per_service.items():
            top = s["clusters"].most_common(1)
            s["top_cluster"] = top[0][0] if top else None
            s["clusters"] = dict(s["clusters"])
            s["avg_rank"] = sum(ranks.get(svc, [9])) / max(1, len(ranks.get(svc, [9])))
            s["link"] = "trace"
            s["relation"] = ("caller" if svc in callers else "callee" if svc in callees
                             else "shared trace" if svc != c["service"] else "this service")
            hops.append(s)
        hops.sort(key=lambda h: h["avg_rank"])
        origin = origin or hops[0]["service"]
        for h in hops:
            if h["service"] == origin:
                h["relation"] = "origin"
        return Correlation(origin=origin, hops=hops, traces=shared,
                           platforms=sorted({h["source_type"] for h in hops if h["source_type"]}),
                           note=f"{shared} of {len(traces)} sampled requests (the first and the latest) failed in "
                                f"more than one service.")

    def call_map(self) -> dict[str, set[str]]:
        """caller -> callees, from the CMDB / application catalogue (both upstream and downstream lists)."""
        calls: dict[str, set[str]] = defaultdict(set)
        for a in self.apps.values():
            calls[a.service].update(a.downstream)
            for up in a.upstream:
                calls[up].add(a.service)
        return dict(calls)

    def _dependency_neighbours(self, service: str, depth: int = 2) -> tuple[dict[str, int], dict[str, int]]:
        """Callers and callees of a service from the CMDB / application catalogue, with their distance."""
        calls = self.call_map()
        called_by: dict[str, set[str]] = defaultdict(set)
        for caller, callees in calls.items():
            for callee in callees:
                called_by[callee].add(caller)

        def walk(graph: dict[str, set[str]]) -> dict[str, int]:
            seen, frontier = {}, {service}
            for d in range(1, depth + 1):
                frontier = {n for f in frontier for n in graph.get(f, ())} - set(seen) - {service}
                for n in frontier:
                    seen[n] = d
            return seen

        return walk(called_by), walk(calls)

    def _burst_start(self, c: dict[str, Any]) -> float:
        """Start of the cluster's current burst: its first active minute in the last hour, else its first event."""
        now = to_epoch(self.now())
        minute = self.store.scalar("SELECT MIN(minute) FROM cluster_minutes WHERE cluster_id = ? AND minute >= ? "
                                   "AND count > 0", (c["cluster_id"], int((now - 3600) // 60)))
        first = self.store.scalar("SELECT MIN(ts) FROM events WHERE cluster_id = ? AND ts >= ?",
                                  (c["cluster_id"], (minute or 0) * 60)) if minute is not None else None
        return float(first or c["first_seen"])

    def _own_hop(self, c: dict[str, Any]) -> dict[str, Any]:
        rows = self.store.query("SELECT id, ts, source, source_type FROM events WHERE cluster_id = ? AND ts >= ? "
                                "ORDER BY ts LIMIT 3", (c["cluster_id"], self._burst_start(c)))
        first = rows[0] if rows else {"ts": c["first_seen"], "source": "", "source_type": ""}
        return {"service": c["service"], "errors": int(c.get("count") or 0), "first_error": f"{from_epoch(first['ts']):%H:%M:%S}",
                "first_error_at": from_epoch(first["ts"]).isoformat(),
                "source_type": first.get("source_type") or "", "source": first.get("source") or "",
                "top_cluster": c["cluster_id"], "clusters": {c["cluster_id"]: int(c.get("count") or 0)},
                "evidence": [f"log:{r['id']}" for r in rows], "link": "time+dependency", "relation": "this service",
                "_first_ts": float(first["ts"]), "_depth": 0}

    def _correlate_timing(self, c: dict[str, Any], exclude: set[str], before_s: int = 300,
                          after_s: int = 600) -> list[dict[str, Any]]:
        """Related services (CMDB callers and callees) with an error burst that starts near this cluster's burst.

        Bursts are measured per cluster, so a service's steady background noise (for example routine login
        warnings) neither hides a real burst nor creates a false one. Failures travel from callee to caller,
        so a caller whose burst began more than a minute before this one is not linked.
        """
        callers, callees = self._dependency_neighbours(c["service"])
        related = {**{s: ("caller", d) for s, d in callers.items()}, **{s: ("callee", d) for s, d in callees.items()}}
        if not related:
            return []
        anchor = self._burst_start(c)
        lo, hi = anchor - before_s, min(anchor + after_s, to_epoch(self.now()))
        minutes = max(1.0, (hi - lo) / 60)
        hops = []
        for svc, (relation, dist) in related.items():
            if svc in exclude:
                continue
            groups = self.store.query(
                "SELECT cluster_id, COUNT(*) AS n, MIN(ts) AS first FROM events WHERE service = ? AND ts >= ? "
                "AND ts < ? AND level_rank >= ? AND cluster_id IS NOT NULL GROUP BY cluster_id", (svc, lo, hi, WARN_RANK))
            if not groups:
                continue
            base = {r["cluster_id"]: r["n"] for r in self.store.query(
                "SELECT cluster_id, COUNT(*) AS n FROM events WHERE service = ? AND ts >= ? AND ts < ? "
                "AND level_rank >= ? GROUP BY cluster_id", (svc, lo - 900, lo, WARN_RANK))}
            # the baseline covers up to 15 minutes before the window, but only as far back as this service has logs
            history = self.store.scalar("SELECT MIN(ts) FROM events WHERE service = ?", (svc,), default=lo) or lo
            base_minutes = (lo - max(lo - 900, history)) / 60
            bursting = {g["cluster_id"]: g["n"] for g in groups
                        if g["n"] >= 3
                        and (base_minutes < 1 or g["n"] / minutes >= 2 * base.get(g["cluster_id"], 0) / base_minutes)
                        and not (relation == "caller" and g["first"] < anchor - 60)}
            if not bursting:
                continue
            ids = list(bursting)
            rows = self.store.query(
                f"SELECT id, ts, source, source_type FROM events WHERE cluster_id IN ({','.join('?' * len(ids))}) "
                f"AND ts >= ? AND ts < ? AND level_rank >= ? ORDER BY ts LIMIT 3", [*ids, lo, hi, WARN_RANK])
            top = max(bursting, key=bursting.get)
            hops.append({"service": svc, "errors": sum(bursting.values()),
                         "first_error": f"{from_epoch(rows[0]['ts']):%H:%M:%S}",
                         "first_error_at": from_epoch(rows[0]["ts"]).isoformat(),
                         "source_type": rows[0]["source_type"] or "", "source": rows[0]["source"] or "",
                         "top_cluster": top, "clusters": dict(Counter(bursting).most_common(5)),
                         "evidence": [f"log:{r['id']}" for r in rows], "link": "time+dependency",
                         "relation": relation, "distance": dist,
                         "_first_ts": float(rows[0]["ts"]), "_depth": dist if relation == "callee" else -dist})
        return hops

    def build_evidence(self, cluster_id: str) -> tuple[EvidencePack, str]:
        c = self.cluster_row(cluster_id)
        pred = self.predict(c)
        samples = self.samples(cluster_id)
        neigh = [r for r in self.neighbours(c) if r["id"] not in {s["id"] for s in samples}]
        is_new, dep = self.new_since_deploy(c)
        app = self.apps.get(c["service"])
        corr = self.correlate(c)
        stack_text = "\n".join((s.get("stack") or "")[:800] for s in samples)
        query = f"{readable_template(c['template'])} {c.get('exception_type') or ''} {stack_text[:300]}"
        sig_text = "\n".join(s["message"] for s in samples) + "\n" + stack_text
        kb = self.index.search(query, service=c["service"], category=pred.category, kinds=("kb",), top_k=3,
                               signature_text=sig_text)
        kb = [h for h in kb if not h.doc.id.startswith("RB-") or h.signature]  # runbooks only on an exact match
        inc = self.index.search(query, service=c["service"], category=pred.category, kinds=("incident",), top_k=3,
                                signature_text=sig_text)
        rollback = None
        for h in self.index.search_text(f"rollback {c['service']} runbook release", top_k=5, kinds=("kb",)):
            a = h.doc.obj
            if "rollback" in f"{a.title} {' '.join(a.tags)}".lower() and (not a.apps or c["service"] in a.apps):
                rollback = a
                break
        crit = app.criticality if app else 3
        recent = self._window_count(cluster_id, to_epoch(self.now()), 15)
        detail = severity_explained(c["level"], crit if app else 0, recent / 15.0, bool(is_new),
                                    app_name=app.display_name or app.service if app else None,
                                    deploy_label=f"first seen after {dep.version}" if is_new and dep else None)
        detail.update(self.level_breakdown(cluster_id))
        sev = detail["severity"]
        if c.get("severity") != sev:  # keep the triage list in step with the explanation shown
            self.store.execute("UPDATE clusters SET severity = ? WHERE cluster_id = ?", (sev, cluster_id))
            c["severity"] = sev
        pack = EvidencePack(
            cluster=c, prediction=pred, samples=[self._line(s, True) for s in samples],
            neighbours=[self._line(r) for r in neigh], app=app, deployment=dep if is_new is not None else dep,
            new_since_deploy=is_new, correlation=corr, kb_hits=kb, incident_hits=inc, rollback_runbook=rollback,
            injection=json.loads(c["injection_detail"]) if c.get("injection_detail") else None,
            severity_detail=detail)
        pack.impact = self.impact(pack)
        return pack, sev

    def level_breakdown(self, cluster_id: str) -> dict[str, Any]:
        """How many events of this cluster each platform reported, and at which (normalised) level."""
        rows = self.store.query("SELECT level, source_type, COUNT(*) AS n FROM events WHERE cluster_id = ? "
                                "GROUP BY level, source_type ORDER BY n DESC", (cluster_id,))
        levels: Counter[str] = Counter()
        platforms: dict[str, dict[str, int]] = defaultdict(dict)
        for r in rows:
            levels[r["level"]] += r["n"]
            platforms[r["source_type"] or "unknown"][r["level"]] = r["n"]
        return {"levels": dict(levels), "by_platform": dict(platforms)}

    def impact(self, pack: EvidencePack) -> dict[str, Any]:
        """What happens if nothing is done, computed from the logs, the CMDB and past incidents (never by an LLM)."""
        c, corr, app = pack.cluster, pack.correlation, pack.app
        cid, service = c["cluster_id"], c["service"]
        now = to_epoch(self.now())
        last, prev = self._window_count(cid, now, 15), self._window_count(cid, now, 30, 15)
        rate, prev_rate = last / 15.0, prev / 15.0
        start = self._burst_start(c)
        if not last:
            trend = "quiet"
        elif not prev and now - start <= 1800:
            trend = "new"
        elif rate > prev_rate * 1.25:
            trend = "rising"
        elif rate < prev_rate * 0.75:
            trend = "falling"
        else:
            trend = "steady"
        traces = self.store.scalar("SELECT COUNT(DISTINCT trace_id) FROM events WHERE cluster_id = ? AND ts >= ? "
                                   "AND trace_id IS NOT NULL", (cid, start), default=0) or 0
        events = self.store.scalar("SELECT COUNT(*) FROM events WHERE cluster_id = ? AND ts >= ?", (cid, start),
                                   default=0) or 0
        failing = c["level"] in ("ERROR", "FATAL")
        noun = "failed requests" if failing else "requests with warnings"
        affected_count, basis = (traces, "distinct trace ids") if traces else (events, "log events (no trace ids)")
        duration = max(0, round((now - start) / 60))
        projected = round(rate * 60)

        failing_now = [{"service": h["service"], "relation": h.get("relation"), "platform": h.get("source_type"),
                        "errors": h.get("errors")} for h in corr.hops if h["service"] != service]
        # at risk: services that call into a failing service (up to two hops away) but are not failing yet
        failing_set = {service} | {h["service"] for h in corr.hops}
        calls = self.call_map()
        at_risk, seen, frontier = [], set(failing_set), set(failing_set)
        for dist in (1, 2):
            nxt = set()
            for svc in sorted({a for a, cs in calls.items() if cs & frontier} - seen):
                meta = self.apps.get(svc)
                via = sorted(calls[svc] & frontier)
                at_risk.append({"service": svc, "distance": dist, "tier": meta.criticality if meta else None,
                                "why": f"calls {', '.join(via)}"})
                nxt.add(svc)
            seen |= nxt
            frontier = nxt

        business = None
        if app:
            business = {"display_name": app.display_name or app.service, "tier": app.criticality,
                        "owner_team": app.owner_team}
        precedent = None
        for h in pack.incident_hits:
            if h.relevance >= 0.5:
                inc = h.doc.obj
                precedent = {"incident": inc.id, "title": inc.title, "what_happened": first_sentence(inc.description),
                             "minutes_to_resolve": round(inc.minutes_to_resolve) if inc.minutes_to_resolve else None,
                             "resolution": first_sentence(inc.resolution)}
                break
        progression = _PROGRESSION.get(pack.prediction.category, _PROGRESSION["Code defect"])
        if not failing:
            progression = ("Warnings only so far: requests still succeed. " + _WARN_PROGRESSION.get(
                pack.prediction.category, "Left alone, warnings like these often turn into errors as load grows."))

        points = []
        if trend == "quiet":
            points.append(f"No new events in the last 15 minutes ({events} since {from_epoch(start):%H:%M} UTC). "
                          f"Confirm it has stopped before closing.")
        else:
            prev_txt = "none" if not prev else f"{prev_rate:.1f}/min"
            points.append(f"{rate:.1f} events/min now (previous 15 min: {prev_txt}), trend {trend}.")
            points.append(f"About {affected_count} {noun} in {duration} min, counted as {basis}.")
            points.append(f"About {projected} more in the next hour if the current rate holds.")
        if failing_now:
            points.append("Already affected: " + ", ".join(
                f"{f['service']} ({f['relation']}{', ' + f['platform'] if f['platform'] else ''})" for f in failing_now)
                + ".")
        if at_risk:
            points.append("At risk next: " + ", ".join(f"{r['service']} ({r['why']})" for r in at_risk[:4]) + ".")
        if business:
            points.append(f"{business['display_name']} is a tier-{business['tier']} service owned by "
                          f"{business['owner_team']}.")
        if precedent:
            mins = f"; it took {precedent['minutes_to_resolve']} min to resolve" if precedent["minutes_to_resolve"] else ""
            points.append(f"Precedent {precedent['incident']} ({precedent['title']}): {precedent['what_happened']}"
                          f"{mins}.")
        points.append(progression)

        if trend == "quiet":
            summary = (f"Quiet for 15 minutes after {events} events. If the cause is not fixed it is likely to "
                       f"come back at the next trigger (traffic peak, job run or restart).")
        else:
            parts = [f"About {projected} more {noun} in the next hour at the current rate ({rate:.1f}/min, {trend})"]
            if failing_now:
                parts.append(f"{', '.join(f['service'] for f in failing_now)} already affected")
            if at_risk:
                parts.append(f"{', '.join(r['service'] for r in at_risk[:3])} at risk next")
            summary = "If nothing is done: " + "; ".join(parts) + "."
            if business and business["tier"] <= 2:
                summary += f" {business['display_name']} is tier {business['tier']}."
        return {"summary": summary, "rate_per_min": round(rate, 2), "previous_rate_per_min": round(prev_rate, 2),
                "trend": trend, "level": c["level"], "affected_requests": affected_count, "basis": basis,
                "label": noun, "first_seen": from_epoch(start).isoformat(), "duration_minutes": duration,
                "projected_next_hour": projected, "affected_services": failing_now, "at_risk_services": at_risk,
                "business": business, "precedent": precedent, "progression": progression, "points": points}

    def poll_once(self) -> dict[str, int]:
        counts = {}
        lookback = timedelta(minutes=self.settings.engine.lookback_minutes)
        for name, src in list(self.sources.items()):
            if not src.enabled:
                continue
            stat = self.poll_stats.setdefault(name, {"polls": 0, "events": 0, "errors": 0})
            try:
                events = src.poll(lookback=lookback)
                stat["polls"] += 1
                stat["events"] += len(events)
                stat["last_ok"] = utcnow().isoformat()
                stat.pop("last_error", None)
                if src.last_warning:
                    stat["last_warning"] = src.last_warning
                else:
                    stat.pop("last_warning", None)
                if events:
                    self.ingest(events)
                counts[name] = len(events)
            except Exception as exc:  # noqa: BLE001
                stat["errors"] += 1
                stat["last_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                log.warning("Poll of %s failed: %s", name, stat["last_error"])
        return counts

    def _poll_loop(self) -> None:
        last_prune = 0.0
        while not self._stop.is_set():
            started = time.time()
            self.poll_once()
            if time.time() - last_prune > 600:
                cutoff = time.time() - self.settings.engine.retention_hours * 3600
                if self.settings.engine.clock == "wall":
                    self.store.prune(cutoff, self.settings.engine.max_stored_events)
                last_prune = time.time()
            self._stop.wait(max(1.0, self.settings.engine.poll_seconds - (time.time() - started)))

    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        t = threading.Thread(target=self._poll_loop, name="ela-poll", daemon=True)
        t.start()
        self._threads.append(t)
        for i in range(max(1, self.settings.engine.guide_workers)):
            w = threading.Thread(target=self._guide_worker, name=f"ela-guide-{i}", daemon=True)
            w.start()
            self._threads.append(w)

    def stop(self) -> None:
        self._stop.set()
        with self._queue_cv:
            self._queue_cv.notify_all()
        for t in self._threads:
            t.join(timeout=5)
        self._threads.clear()

    # ------------------------------------------------------------------
    # uploads
    # ------------------------------------------------------------------

    def analyze_text(self, text: str, filename: str = "upload.log", service: str | None = None,
                     generate: int = 5, force: bool = False) -> dict[str, Any]:
        """Analyze an uploaded log. The same content uploaded again is not ingested twice (counts would double);
        the earlier result comes back marked ``duplicate``. ``force`` analyzes it again anyway."""
        digest = hashlib.sha256(f"{service or ''}\0{text}".encode("utf-8", "replace")).hexdigest()
        if not force:
            prev = self.store.one("SELECT ts, filename, result FROM uploads WHERE hash = ?", (digest,))
            if prev:
                out = json.loads(prev["result"])
                out.update({"duplicate": True, "filename": filename, "note":
                            f"This content was already analyzed (as {prev['filename']} at "
                            f"{from_epoch(prev['ts']):%H:%M:%S} UTC), so nothing was added twice. Upload with "
                            f"force to analyze it again."})
                return out
        out = self._analyze_text(text, filename, service, generate)
        self.store.execute("INSERT OR REPLACE INTO uploads(hash, ts, filename, result) VALUES (?,?,?,?)",
                           (digest, time.time(), filename, json.dumps(out, default=str)))
        out["duplicate"] = False
        return out

    def _analyze_text(self, text: str, filename: str, service: str | None, generate: int) -> dict[str, Any]:
        t0 = time.perf_counter()
        lines = text.splitlines()
        fmt = detect_format(lines)
        default_service = service or re.sub(r"[_.].*$", "", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]) or "upload"
        events = parse_lines(lines, fmt, default_service=default_service, source=f"upload:{filename}",
                             source_type="upload")
        t_parse = time.perf_counter() - t0
        res = self.ingest(events, queue_guides=True, guide_delay=0)
        t_guides = time.perf_counter()
        ranked = sorted(res.clusters, key=self._prio, reverse=True)[:generate]
        with self._queue_cv:
            for cid in ranked:
                self._queue.pop(cid, None)
        for cid in ranked:
            c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cid,))
            if c and not self.store.scalar("SELECT 1 FROM guides WHERE cache_key = ?", (self.cache_key(c),)):
                self._safe_generate(cid)
        return {
            "ingest_id": res.ingest_id, "filename": filename, "lines": len(lines), "events": res.events,
            "format": fmt, "analyzed": res.analyzed, "templates": len(res.clusters), "new_templates": len(res.new_clusters),
            "multiline_joined": sum(1 for e in events if e.stack_trace), "masked": dict(res.masked),
            "deployments": [d.model_dump(mode="json") for d in res.deployments], "injections": res.injections,
            "clusters": ranked, "services": sorted({e.service for e in events}),
            "time_range": [events[0].timestamp.isoformat(), events[-1].timestamp.isoformat()] if events else None,
            "timings": {"parse_s": round(t_parse, 3), **res.timings,
                        "guides_s": round(time.perf_counter() - t_guides, 3)},
        }

    # ------------------------------------------------------------------
    # queries for the API
    # ------------------------------------------------------------------

    def guide_status(self, band: str | None) -> str:
        return {"high": "Guide ready", "medium": "Verify first", "low": "Escalated"}.get(band or "", "Analyzing")

    def list_clusters(self, service: str | None = None, window_minutes: int = 60, only_new: bool = False,
                      limit: int = 300, scope: set[str] | None = None) -> list[dict[str, Any]]:
        now = to_epoch(self.now())
        start = now - window_minutes * 60
        sql = "SELECT * FROM clusters WHERE last_seen >= ?"
        params: list[Any] = [start]
        if service:
            sql += " AND service = ?"
            params.append(service)
        scope_sql, scope_params = self.scope_sql(scope)
        sql += scope_sql
        params += scope_params
        rows = self.store.query(sql + " ORDER BY priority DESC LIMIT ?", [*params, limit])
        if not rows:
            return []
        ids = [r["cluster_id"] for r in rows]
        minutes = defaultdict(dict)
        for m in self.store.query(f"SELECT * FROM cluster_minutes WHERE cluster_id IN ({','.join('?' * len(ids))}) "
                                  f"AND minute >= ?", [*ids, int(start // 60)]):
            minutes[m["cluster_id"]][m["minute"]] = m["count"]
        guides = {g["cluster_id"]: g for g in self.store.query(
            f"SELECT cluster_id, score, band, generated_by, json, MAX(created) AS created FROM guides "
            f"WHERE cluster_id IN ({','.join('?' * len(ids))}) GROUP BY cluster_id", ids)}
        buckets = 12
        width = window_minutes / buckets
        out = []
        for r in rows:
            mins = minutes.get(r["cluster_id"], {})
            trend = [0] * buckets
            for m, n in mins.items():
                idx = int((m * 60 - start) / 60 // width)
                if 0 <= idx < buckets:
                    trend[idx] += n
            is_new, dep = self.new_since_deploy(r)
            if only_new and not is_new:
                continue
            g = guides.get(r["cluster_id"])
            out.append({
                "cluster_id": r["cluster_id"], "service": r["service"], "template": r["template"],
                "level": r["level"], "count": r["count"], "window_count": sum(mins.values()), "trend": trend,
                "first_seen": from_epoch(r["first_seen"]).isoformat(), "last_seen": from_epoch(r["last_seen"]).isoformat(),
                "new_since_deploy": is_new, "deploy_version": dep.version if dep and is_new else None,
                "category": r["category"], "category_prob": r["category_prob"], "severity": r["severity"],
                "priority": r["priority"], "confidence": g["score"] if g else None, "band": g["band"] if g else None,
                "guide": self.guide_status(g["band"] if g else None), "injection": bool(r["injection"]),
                "platforms": sorted({s.split(":")[0] for s in json.loads(r["sources"] or "[]")}),
                "owner_team": self.apps[r["service"]].owner_team if r["service"] in self.apps else None,
                "client": self.apps[r["service"]].client if r["service"] in self.apps else "",
                "queue": route(self, r["service"], g["band"] if g else None)["queue"],
                "novelty": novelty(self, r, _guide_or_none(g), is_new)["status"],
            })
        return out

    def timeline(self, service: str | None = None, window_minutes: int = 60,
                 scope: set[str] | None = None) -> dict[str, Any]:
        now = to_epoch(self.now())
        start = now - window_minutes * 60
        sql = ("SELECT CAST(ts / 60 AS INTEGER) AS minute, service, COUNT(*) AS n FROM events "
               "WHERE ts >= ? AND level_rank >= ?")
        params: list[Any] = [start, LEVEL_RANK["ERROR"]]
        if service:
            sql += " AND service = ?"
            params.append(service)
        scope_sql, scope_params = self.scope_sql(scope)
        rows = self.store.query(sql + scope_sql + " GROUP BY minute, service ORDER BY minute", params + scope_params)
        deps = self.store.query("SELECT * FROM deployments WHERE ts >= ?" + scope_sql + " ORDER BY ts",
                                [start, *scope_params])
        return {
            "start": from_epoch(start).isoformat(), "end": from_epoch(now).isoformat(),
            "points": [{"time": from_epoch(r["minute"] * 60).isoformat(), "service": r["service"], "errors": r["n"]}
                       for r in rows],
            "deployments": [{"service": d["service"], "version": d["version"], "previous_version": d["previous_version"],
                             "time": from_epoch(d["ts"]).isoformat(), "env": d["env"], "source": d["source"]}
                            for d in deps if not service or d["service"] == service],
        }

    def release_guard(self, window_minutes: int = 180, compare_minutes: int = 15,
                      scope: set[str] | None = None) -> list[dict[str, Any]]:
        """For each recent deployment: error rate before vs after, and templates first seen with the new version."""
        now = to_epoch(self.now())
        out = []
        scope_sql, scope_params = self.scope_sql(scope)
        for d in self.store.query("SELECT * FROM deployments WHERE ts >= ?" + scope_sql + " ORDER BY ts DESC",
                                  [now - window_minutes * 60, *scope_params]):
            ts, svc = d["ts"], d["service"]
            after_span = max(60.0, min(compare_minutes * 60, now - ts))
            before = self.store.scalar("SELECT COUNT(*) FROM events WHERE service = ? AND level_rank >= ? AND ts >= ? "
                                       "AND ts < ?", (svc, LEVEL_RANK["ERROR"], ts - compare_minutes * 60, ts), default=0)
            after = self.store.scalar("SELECT COUNT(*) FROM events WHERE service = ? AND level_rank >= ? AND ts >= ? "
                                      "AND ts < ?", (svc, LEVEL_RANK["ERROR"], ts, ts + after_span), default=0)
            rate_before = before / compare_minutes
            rate_after = after / (after_span / 60)
            had_history = bool(self.store.scalar("SELECT 1 FROM events WHERE service = ? AND ts < ? LIMIT 1",
                                                 (svc, ts - 30)))
            new = []
            if had_history:
                for c in self.store.query("SELECT cluster_id, template, count, level, first_seen FROM clusters WHERE "
                                          "service = ? AND first_seen >= ? ORDER BY count DESC", (svc, ts - 60)):
                    g = self.store.one("SELECT score, band FROM guides WHERE cluster_id = ? ORDER BY created DESC "
                                       "LIMIT 1", (c["cluster_id"],))
                    new.append({"cluster_id": c["cluster_id"], "template": c["template"], "count": c["count"],
                                "level": c["level"], "first_seen": from_epoch(c["first_seen"]).isoformat(),
                                "band": g["band"] if g else None})
            ratio = (rate_after / rate_before) if rate_before else (float("inf") if rate_after else 1.0)
            significant_new = [c for c in new if c["count"] >= self.settings.engine.min_events_for_guide]
            if significant_new or (ratio >= 2 and after >= 10):
                verdict, reason = "Regression suspected", (
                    f"{len(significant_new)} error template(s) first seen with {d['version']}" if significant_new else
                    f"error rate up {'from 0' if not rate_before else f'{ratio:.1f}x'} since the deploy")
            elif ratio >= 1.3 and after >= 5:
                verdict, reason = "Watch", f"error rate up {ratio:.1f}x since the deploy"
            else:
                verdict, reason = "No regression seen", "no new error templates and no rise in error rate"
            rollback = None
            for h in self.index.search_text(f"rollback {svc} runbook release", top_k=5, kinds=("kb",)):
                if "rollback" in f"{h.doc.title} {' '.join(h.doc.obj.tags)}".lower() and \
                        (not h.doc.apps or svc in h.doc.apps):
                    rollback = {"id": h.doc.id, "title": h.doc.title}
                    break
            out.append({"service": svc, "env": d["env"], "version": d["version"], "previous_version": d["previous_version"],
                        "time": from_epoch(ts).isoformat(), "source": d["source"], "change_id": d["change_id"],
                        "errors_before": before, "errors_after": after, "rate_before": round(rate_before, 2),
                        "rate_after": round(rate_after, 2), "after_minutes": round(after_span / 60, 1),
                        "new_templates": new, "verdict": verdict, "reason": reason, "rollback_runbook": rollback,
                        "history": had_history})
        return out

    def overview(self, service: str | None = None, window_minutes: int = 60,
                 scope: set[str] | None = None) -> dict[str, Any]:
        now = to_epoch(self.now())
        start = now - window_minutes * 60
        svc_sql, svc_params = (" AND service = ?", [service]) if service else ("", [])
        scope_sql, scope_params = self.scope_sql(scope)
        svc_sql, svc_params = svc_sql + scope_sql, svc_params + scope_params
        errors = self.store.scalar(f"SELECT COUNT(*) FROM events WHERE ts >= ? AND level_rank >= ?{svc_sql}",
                                   [start, LEVEL_RANK["ERROR"], *svc_params], default=0)
        prev = self.store.scalar(f"SELECT COUNT(*) FROM events WHERE ts >= ? AND ts < ? AND level_rank >= ?{svc_sql}",
                                 [start - window_minutes * 60, start, LEVEL_RANK["ERROR"], *svc_params], default=0)
        clusters = self.list_clusters(service, window_minutes, scope=scope)
        new = [c for c in clusters if c["new_since_deploy"]]
        deps = self.timeline(service, window_minutes, scope=scope)["deployments"]
        return {
            "now": from_epoch(now).isoformat(), "errors": errors, "errors_prev": prev,
            "active_clusters": len(clusters), "new_since_deploy": len(new),
            "high_confidence": sum(1 for c in clusters if c["band"] == "high"),
            "escalations": sum(1 for c in clusters if c["band"] == "low"),
            "injections": sum(1 for c in clusters if c["injection"]),
            "deployments": deps, "new_clusters": [c["cluster_id"] for c in new],
            "queue": len(self._queue), "llm": self.llm.label,
        }

    def cluster_detail(self, cluster_id: str, ensure_guide: bool = True) -> dict[str, Any]:
        guide, grow = self.latest_guide(cluster_id)
        if guide is None and ensure_guide:
            guide = self.generate_guide(cluster_id)
            grow = {"generated_by": guide.generated_by}
        pack, sev = self.build_evidence(cluster_id)
        c = pack.cluster
        cited = set()
        if guide:
            for h in guide.hypotheses:
                cited.update(h.evidence)
            cited.update(s.source for s in guide.resolution_steps if s.source)
            cited.update(re.findall(r"log:\d+", guide.probable_root_cause or ""))
        lines = sorted(pack.samples + pack.neighbours, key=lambda ln: ln.ts)
        detail = {
            "cluster": {k: v for k, v in c.items() if k not in ("versions", "envs", "sources")},
            "severity": sev,
            "severity_detail": pack.severity_detail,
            "impact": pack.impact,
            "guide": guide.model_dump(mode="json") if guide else None,
            "guide_meta": {"generated_by": grow.get("generated_by") if grow else None},
            "prediction": {"category": pack.prediction.category, "probability": pack.prediction.probability,
                           "source": pack.prediction.source,
                           "neighbours": [{"template": t, "category": cat, "similarity": round(s, 3)}
                                          for t, cat, s in pack.prediction.neighbours[:5]]},
            "lines": [{"id": ln.id, "ts": ln.ts.isoformat(), "level": ln.level, "service": ln.service,
                       "source": ln.source, "message": ln.message, "stack": ln.stack,
                       "cited": ln.id in cited, "own": ln.cluster_id == cluster_id} for ln in lines],
            "new_since_deploy": pack.new_since_deploy,
            "deployment": pack.deployment.model_dump(mode="json") if pack.deployment else None,
            "app": pack.app.model_dump() if pack.app else None,
            "graph": build_incident_graph(self, pack, sev, {s.source for s in guide.resolution_steps if s.source}
                                          if guide else None),
            "correlation": {"origin": pack.correlation.origin, "traces": pack.correlation.traces,
                            "platforms": pack.correlation.platforms, "hops": pack.correlation.hops,
                            "method": pack.correlation.method, "note": pack.correlation.note},
            "kb": [{"id": h.doc.id, "title": h.doc.title, "relevance": h.relevance, "signature": h.signature,
                    "url": getattr(h.doc.obj, "url", None), "source": getattr(h.doc.obj, "source", "")}
                   for h in pack.kb_hits],
            "incidents": [{"id": h.doc.id, "title": h.doc.title, "relevance": h.relevance,
                           "service": h.doc.obj.service, "resolution": h.doc.obj.resolution,
                           "opened_at": h.doc.obj.opened_at.isoformat() if h.doc.obj.opened_at else None,
                           "minutes_to_resolve": h.doc.obj.minutes_to_resolve, "source": h.doc.obj.source,
                           "url": h.doc.obj.url}
                          for h in pack.incident_hits],
            "injection": pack.injection,
            "feedback": self.store.query("SELECT user, action, category, note, ts FROM feedback WHERE cluster_id = ? "
                                         "ORDER BY ts DESC LIMIT 10", (cluster_id,)),
        }
        # SLA risk, routing, novelty, Kubernetes context, deep links, deployment marker, similar-incident summary
        detail.update(workspace_extras(self, detail, guide, pack.deployment))
        return detail

    # -- feedback and learning ---------------------------------------------

    def feedback(self, cluster_id: str, user: str, action: str, category: str | None = None,
                 note: str | None = None, manual_minutes: float | None = None) -> dict[str, Any]:
        c = self.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (cluster_id,))
        if not c:
            raise KeyError(cluster_id)
        guide, grow = self.latest_guide(cluster_id)
        score = guide.confidence.score if guide and guide.confidence else None
        band = guide.confidence.band if guide and guide.confidence else None
        self.store.execute("INSERT INTO feedback(cluster_id, guide_key, user, action, category, note, score, band, ts,"
                           " manual_minutes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (cluster_id, grow["cache_key"] if grow else None, user, action, category, note, score,
                            band, time.time(), manual_minutes))
        result: dict[str, Any] = {"ok": True}
        if action == "correct" and category:
            if category not in CATEGORIES:
                raise ValueError(f"Unknown category {category!r}")
            text = self._class_text(c)
            self.classifier.learn(text, category)  # learned immediately, no retraining
            self.store.execute("INSERT INTO labels(template, category, service, user, ts) VALUES (?,?,?,?,?)",
                               (text, category, c["service"], user, time.time()))
            self.store.execute("UPDATE clusters SET category=?, category_prob=0.99, category_source='user' "
                               "WHERE cluster_id=?", (category, cluster_id))
            self.store.execute("DELETE FROM guides WHERE cluster_id = ?", (cluster_id,))
            guide = self.generate_guide(cluster_id)
            result["guide"] = guide.model_dump(mode="json")
            # every other cluster with the same wording benefits at once
            result["reclassified"] = self._reclassify_similar(text, category, exclude=cluster_id)
        elif action == "accept" and guide:
            title = f"{c['service']}: {readable_template(c['template'])[:90]}"
            body = self._draft_body(guide)
            self.store.execute("INSERT INTO kb_drafts(cluster_id, title, body, status, user, created) VALUES "
                               "(?,?,?,?,?,?)", (cluster_id, title, body, "awaiting review", user, time.time()))
            result["draft"] = title
        return result

    def _reclassify_similar(self, text: str, category: str, exclude: str) -> list[str]:
        changed = []
        for r in self.store.query("SELECT * FROM clusters WHERE cluster_id != ? AND category != ? AND "
                                  "(category_source IS NULL OR category_source != 'user')", (exclude, category)):
            pred = self.classifier.predict(self._class_text(r))
            if pred.category == category and pred.source == "learned":
                self.store.execute("UPDATE clusters SET category=?, category_prob=?, category_source='learned' "
                                   "WHERE cluster_id=?", (category, pred.probability, r["cluster_id"]))
                changed.append(r["cluster_id"])
        return changed

    @staticmethod
    def _draft_body(g: ResolutionGuide) -> str:
        lines = [f"## Symptoms\n{g.summary}", f"## Cause\n{g.probable_root_cause or g.hypotheses[0].cause}"]
        diag = [s for s in g.resolution_steps if s.type == "diagnostic"]
        change = [s for s in g.resolution_steps if s.type == "change"]
        lines.append("## Diagnostic steps\n" + "\n".join(f"{i}. {s.action}" for i, s in enumerate(diag, 1)))
        lines.append("## Resolution steps\n" + "\n".join(f"{i}. [change] {s.action}" for i, s in enumerate(change, 1)))
        lines.append(f"## Verification\n{g.verification or ''}")
        return "\n\n".join(lines)

    # -- knowledge views ---------------------------------------------------

    def kb_search(self, q: str, top_k: int = 8) -> list[dict[str, Any]]:
        """One search across runbooks, the known-error database (KB) and past incidents / RCAs."""
        out = []
        for h in self.index.search_text(q, top_k=top_k):
            o = h.doc.obj
            if isinstance(o, Incident):
                kind = "rca"
            elif h.doc.id.startswith("RB-") or {"runbook", "rollback"} & {t.lower() for t in getattr(o, "tags", [])}:
                kind = "runbook"
            else:
                kind = "known_error"
            out.append({"id": h.doc.id, "kind": kind, "title": h.doc.title, "category": h.doc.category,
                        "relevance": h.relevance, "source": getattr(o, "source", ""), "url": getattr(o, "url", None),
                        "summary": _clip(getattr(o, "cause", "") or getattr(o, "resolution", "") or
                                         getattr(o, "symptoms", ""), 300),
                        "updated_at": o.updated_at.isoformat() if getattr(o, "updated_at", None) else None,
                        "minutes_to_resolve": getattr(o, "minutes_to_resolve", None)})
        return sorted(out, key=lambda r: -(r["relevance"] or 0))

    def kb_gaps(self, window_minutes: int = 24 * 60) -> list[dict[str, Any]]:
        out = []
        for c in self.list_clusters(window_minutes=window_minutes):
            g, _ = self.latest_guide(c["cluster_id"])
            if g is None:
                continue
            if not g.sources:
                out.append({"cluster_id": c["cluster_id"], "service": c["service"], "template": c["template"],
                            "events": c["count"], "category": c["category"],
                            "drafts": self.store.scalar("SELECT COUNT(*) FROM kb_drafts WHERE cluster_id = ?",
                                                        (c["cluster_id"],), default=0)})
        return sorted(out, key=lambda r: -r["events"])

    def kb_drafts(self) -> list[dict[str, Any]]:
        return self.store.query("SELECT * FROM kb_drafts ORDER BY created DESC LIMIT 50")

    # -- insights (all computed from real activity; nothing invented) --------

    def insights(self) -> dict[str, Any]:
        fb = self.store.query("SELECT f.*, c.first_seen FROM feedback f JOIN clusters c USING(cluster_id)")
        accepts = [f for f in fb if f["action"] == "accept"]
        rated = [f for f in fb if f["action"] in ("accept", "correct", "reject")]
        mttd = [max(0.0, (f["ts"] - f["first_seen"]) / 60) for f in accepts] if self.settings.engine.clock == "wall" else []
        calibration = []
        for band in ("high", "medium", "low"):
            rows = [f for f in rated if f["band"] == band]
            if rows:
                calibration.append({"band": band, "rated": len(rows),
                                    "accepted": sum(1 for f in rows if f["action"] == "accept") / len(rows)})
        counters = self.store.counters()
        usage = self.store.one("SELECT COUNT(*) AS calls, SUM(prompt_tokens) AS p, SUM(completion_tokens) AS c "
                               "FROM llm_usage") or {}
        guides = self.store.one("SELECT COUNT(*) AS n, AVG(score) AS avg_score FROM guides") or {}
        bands = {r["band"]: r["n"] for r in self.store.query("SELECT band, COUNT(*) AS n FROM guides GROUP BY band")}
        top = self.store.query("SELECT cluster_id, service, template, count, category FROM clusters "
                               "ORDER BY count DESC LIMIT 8")
        by_app = self.store.query("SELECT service, COUNT(*) AS clusters, SUM(count) AS events FROM clusters "
                                  "GROUP BY service ORDER BY events DESC")
        cats = self.store.query("SELECT category, COUNT(*) AS clusters, SUM(count) AS events FROM clusters "
                                "GROUP BY category ORDER BY events DESC")
        return {
            "feedback": {"rated": len(rated), "accepted": len(accepts),
                         "acceptance_rate": (len(accepts) / len(rated)) if rated else None},
            "mttd_minutes": (sum(mttd) / len(mttd)) if mttd else None,
            "calibration": calibration,
            "funnel": {"raw_events": int(counters.get("raw_events", 0)),
                       "analyzed_events": int(counters.get("analyzed_events", 0)),
                       "templates": self.store.scalar("SELECT COUNT(*) FROM clusters", default=0),
                       "guides": int(guides.get("n") or 0), "guides_llm": int(counters.get("guides_llm", 0)),
                       "llm_calls": int(usage.get("calls") or 0),
                       "tokens": int((usage.get("p") or 0) + (usage.get("c") or 0)),
                       "cache_hits": int(counters.get("guide_cache_hits", 0))},
            "masked": {k.split(":", 1)[1]: int(v) for k, v in counters.items() if k.startswith("masked:")},
            "bands": bands, "avg_confidence": guides.get("avg_score"),
            "top_templates": top, "by_app": by_app, "by_category": cats,
            "learned_labels": self.store.scalar("SELECT COUNT(*) FROM labels", default=0),
            "llm": self.llm.label,
        }

    # -- sources -------------------------------------------------------------

    def sources_status(self) -> list[dict[str, Any]]:
        out = []
        for entry in self.settings.sources:
            name = entry.get("name") or entry.get("type")
            src = self.sources.get(name)
            d = src.describe() if src else {"name": name, "type": entry.get("type"), "enabled": entry.get("enabled", True),
                                            "config": {}, "last_error": self.source_errors.get(name)}
            d["poll"] = self.poll_stats.get(name, {})
            out.append(d)
        for p in self.providers:
            out.append({"name": p.name, "type": f"{p.type} (knowledge)", "enabled": p.enabled,
                        "serves": sorted(getattr(p, "serves", set())), "last_error": p.last_error})
        return out

    def test_source(self, name: str) -> dict[str, Any]:
        src = self.sources.get(name)
        if src is None:
            prov = next((p for p in self.providers if p.name == name), None)
            if prov is None:
                raise KeyError(name)
            return prov.test_connection().model_dump()
        return src.test_connection().model_dump()

    # -- log search for "Ask the logs" ---------------------------------------

    def search_logs(self, *, service: str | None = None, text: str | None = None, env: str | None = None,
                    level: str | None = None, start: datetime | None = None, end: datetime | None = None,
                    trace_id: str | None = None, cluster_id: str | None = None, live: bool = False,
                    max_rows: int = 2000, services: list[str] | None = None,
                    text_any: list[str] | None = None) -> dict[str, Any]:
        """``services`` limits the search to those services (a client's, or a user's tenants);
        ``text_any`` matches any of several phrasings ("timeout", "timed out")."""
        end = end or self.now()
        start = start or end - timedelta(hours=24)
        queries: list[dict[str, Any]] = []
        sql = "SELECT * FROM events WHERE ts >= ? AND ts < ?"
        params: list[Any] = [to_epoch(start), to_epoch(end)]
        desc = [f"{start:%Y-%m-%d %H:%M} .. {end:%Y-%m-%d %H:%M} UTC"]
        if service:
            sql += " AND service = ?"
            params.append(service)
            desc.append(f"service={service}")
        if services is not None and not service:
            frag, extra = self.scope_sql(set(services))
            sql += frag
            params += extra
            desc.append(f"service in ({', '.join(sorted(services))})" if services else "no services in scope")
        if env:
            sql += " AND LOWER(env) = LOWER(?)"
            params.append(env)
            desc.append(f"env={env}")
        if level:
            sql += " AND level_rank >= ?"
            params.append(LEVEL_RANK.get(level.upper(), WARN_RANK))
            desc.append(f"level>={level.upper()}")
        if trace_id:
            sql += " AND trace_id = ?"
            params.append(trace_id)
            desc.append(f"trace_id={trace_id}")
        if cluster_id:
            sql += " AND cluster_id = ?"
            params.append(cluster_id)
            desc.append(f"template={cluster_id}")
        if text:
            sql += " AND message LIKE ?"
            params.append(f"%{text}%")
            desc.append(f'text~"{text}"')
        if text_any:
            sql += " AND (" + " OR ".join("message LIKE ?" for _ in text_any) + ")"
            params += [f"%{t}%" for t in text_any]
            desc.append("text~(" + " | ".join(f'"{t}"' for t in text_any) + ")")
        rows = self.store.query(sql + " ORDER BY ts LIMIT ?", [*params, max_rows])
        queries.append({"system": "Analyzer store (ingested, masked events)", "query": "; ".join(desc), "rows": len(rows)})
        if live:
            for name, src in self.sources.items():
                if not src.enabled or src.type == "file":
                    continue
                q = LogQuery(start=start, end=end, services=[service] if service else sorted(services or []), text=text,
                             text_any=list(text_any or []),
                             trace_ids=[trace_id] if trace_id else [], env=env, max_rows=min(max_rows, 1000),
                             levels=[lv for lv in ("WARN", "ERROR", "FATAL")
                                     if LEVEL_RANK[lv] >= LEVEL_RANK.get((level or "").upper(), 0)] if level else [])
                rendered = src.render_query(src.clamp(q)) if hasattr(src, "render_query") else f"{src.type} query"
                try:
                    evs = src.fetch(q)
                    for ev in evs:
                        self.masker.mask_event(ev)
                    queries.append({"system": f"{src.type}:{name}", "query": rendered, "rows": len(evs)})
                    rows += [{"id": None, "ts": to_epoch(e.timestamp), "level": e.level, "service": e.service,
                              "env": e.env, "message": e.message, "source": name, "source_type": src.type,
                              "trace_id": e.trace_id, "cluster_id": None} for e in evs]
                except Exception as exc:  # noqa: BLE001
                    queries.append({"system": f"{src.type}:{name}", "query": rendered, "error": str(exc)[:200]})
        by_day: Counter[str] = Counter()
        by_service: Counter[str] = Counter()
        by_env: Counter[str] = Counter()
        for r in rows:
            by_day[f"{from_epoch(r['ts']):%Y-%m-%d}"] += 1
            by_service[r["service"]] += 1
            by_env[(r.get("env") or "?")] += 1
        return {
            "count": len(rows), "by_day": dict(sorted(by_day.items())), "by_service": dict(by_service),
            "by_env": dict(by_env),
            "first": from_epoch(rows[0]["ts"]).isoformat() if rows else None,
            "last": from_epoch(rows[-1]["ts"]).isoformat() if rows else None,
            "samples": [{"id": f"log:{r['id']}" if r.get("id") else None, "ts": from_epoch(r["ts"]).isoformat(),
                         "level": r["level"], "service": r["service"], "env": r.get("env"),
                         "message": r["message"][:300], "source": r.get("source")} for r in rows[:8]],
            "queries": queries,
        }

    # -- demo generator control (demo mode only) ----------------------------

    def demo_call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.settings.demo.enabled or not self.settings.demo.generator_url:
            raise RuntimeError("Demo mode is off")
        url = self.settings.demo.generator_url.rstrip("/") + path
        resp = httpx.request(method, url, json=body, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def reset(self) -> None:
        with self._lock:
            with self._queue_cv:
                self._queue.clear()
            self.store.reset()
            self.clusters.reset()
            self._versions.clear()
            for src in self.sources.values():
                src._cursor = None
                src._seen.clear()
                src._seen_set.clear()
            self.reload_knowledge()
