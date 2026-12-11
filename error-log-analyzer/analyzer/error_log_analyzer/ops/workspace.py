"""Per-incident additions for the incident workspace.

* SLA risk predictor - age + expected fix time (from how long similar incidents took) against the target.
* Confidence-based routing - who should act: on-call engineer, L2/L3 review, or the SME group.
* Novelty - a signature never seen before (and with no known-error match) is flagged first.
* Kubernetes context - pods, namespace, restarts and OOMKilled events around the incident.
* Deep links - each evidence line opens the same search in Splunk, Kibana or Grafana.
* Deployment marker and similar-incident summary, as one-line facts.

Everything is computed from stored events, the guide and the knowledge base; nothing is invented.
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from error_log_analyzer.store import from_epoch, to_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine
    from error_log_analyzer.models import ResolutionGuide

NEW_HOURS = 24  # a signature first seen within this many hours, with no known-error match, is "new"


# ---------------------------------------------------------------------------
# SLA risk
# ---------------------------------------------------------------------------

def expected_fix_minutes(engine: "Engine", severity: str, guide: "ResolutionGuide | None",
                         category: str | None = None) -> tuple[float, str]:
    """Median time similar incidents took to resolve; else same-category incidents; else the configured default."""
    if guide:
        times = [m for i in guide.similar_incidents if (inc := engine.incidents.get(i)) and
                 (m := inc.minutes_to_resolve) is not None]
        if times:
            return statistics.median(times), f"median of {len(times)} similar incident{'s' if len(times) > 1 else ''}"
    if category:
        times = [i.minutes_to_resolve for i in engine.incidents.values()
                 if i.category == category and i.minutes_to_resolve is not None]
        if len(times) >= 2:
            return statistics.median(times), f"median of {len(times)} past {category} incidents"
    default = engine.settings.sla.default_fix_minutes.get(severity, 480)
    return float(default), f"default for {severity} (no similar incident with a resolve time)"


def sla_risk(engine: "Engine", c: dict[str, Any], guide: "ResolutionGuide | None",
             services_involved: int = 1) -> dict[str, Any]:
    """Predict whether an open incident will breach its resolution target.

    predicted = age + expected fix time x complexity. Complexity grows when confidence is low, when no
    knowledge article matched, and with each extra service involved; a cited runbook lowers it.
    """
    sev = c.get("severity") or "P4"
    target = float(engine.settings.sla.targets_minutes.get(sev, 4320))
    now = to_epoch(engine.now())
    first = c["first_seen"] if isinstance(c["first_seen"], (int, float)) else to_epoch(
        datetime.fromisoformat(c["first_seen"]))
    age = max(0.0, (now - first) / 60)
    fix, basis = expected_fix_minutes(engine, sev, guide, c.get("category"))
    factors: list[dict[str, Any]] = []
    mult = 1.0
    band = guide.confidence.band if guide and guide.confidence else None
    if band == "low":
        mult += 0.35
        factors.append({"factor": "low confidence: needs an SME", "effect": "+35%"})
    elif band == "medium":
        mult += 0.15
        factors.append({"factor": "medium confidence: needs review", "effect": "+15%"})
    kb = [s for s in (guide.sources if guide else []) if not s.startswith(("INC", "deploy:", "log:"))]
    if guide and not kb:
        mult += 0.2
        factors.append({"factor": "no knowledge article matched", "effect": "+20%"})
    if services_involved > 1:
        extra = min(services_involved - 1, 4) * 0.1
        mult += extra
        factors.append({"factor": f"{services_involved} services involved", "effect": f"+{extra:.0%}"})
    if guide and any(s.source and s.source.startswith("RB-") for s in guide.resolution_steps):
        mult -= 0.15
        factors.append({"factor": "runbook available", "effect": "-15%"})
    remaining = fix * mult
    predicted = age + remaining
    ratio = predicted / target if target else 0.0
    status = ("likely breach" if ratio >= 1 else "at risk" if ratio >= engine.settings.sla.at_risk_ratio
              else "on track")
    return {"status": status, "target_minutes": target, "age_minutes": round(age, 1),
            "expected_fix_minutes": round(remaining, 1), "predicted_minutes": round(predicted, 1),
            "ratio": round(ratio, 2), "basis": basis, "factors": factors,
            "breach_at": (from_epoch(first) + timedelta(minutes=target)).isoformat(),
            "summary": _sla_text(sev, status, age, remaining, target)}


def _fmt_min(m: float) -> str:
    if m < 90:
        return f"{m:.0f} min"
    if m < 48 * 60:
        return f"{m / 60:.1f} h"
    return f"{m / 1440:.1f} days"


def _sla_text(sev: str, status: str, age: float, remaining: float, target: float) -> str:
    return (f"{sev} target {_fmt_min(target)}: open {_fmt_min(age)}, about {_fmt_min(remaining)} more expected "
            f"-> {status}.")


# ---------------------------------------------------------------------------
# Routing by confidence
# ---------------------------------------------------------------------------

ROUTES = {
    "act": {"label": "Act now", "who": "On-call engineer (L1/L2)",
            "why": "High confidence: the guide is backed by matching knowledge and evidence."},
    "review": {"label": "L2/L3 review", "who": "L2/L3 engineer",
               "why": "Medium confidence: check the leading hypothesis before any change."},
    "sme": {"label": "SME queue", "who": "",
            "why": "Low confidence: the evidence does not settle the cause; an expert should decide."},
    "pending": {"label": "Analysing", "who": "", "why": "The guide is still being written."},
}


def route(engine: "Engine", service: str, band: str | None, weakest: str = "") -> dict[str, Any]:
    key = {"high": "act", "medium": "review", "low": "sme"}.get(band or "", "pending")
    r = dict(ROUTES[key], queue=key)
    app = engine.apps.get(service)
    if key == "sme":
        r["who"] = (app.sme_group or app.owner_team) if app else "Unassigned SME group"
        if weakest:
            r["why"] += f" Weakest signal: {weakest}."
    elif key in ("act", "review") and app:
        r["who"] = f"{r['who']} - {app.owner_team}"
    return r


# ---------------------------------------------------------------------------
# Novelty ("new error" detection)
# ---------------------------------------------------------------------------

def novelty(engine: "Engine", c: dict[str, Any], guide: "ResolutionGuide | None", new_since_deploy: bool) -> dict[str, Any]:
    first = c["first_seen"] if isinstance(c["first_seen"], (int, float)) else to_epoch(
        datetime.fromisoformat(c["first_seen"]))
    age_h = (to_epoch(engine.now()) - first) / 3600
    known = bool(guide and any(not s.startswith(("deploy:", "log:")) for s in guide.sources))
    if age_h <= NEW_HOURS and not known:
        status, text = "new", "Never seen before and no known-error match: look at this first."
    elif new_since_deploy:
        status, text = "new_since_deploy", "First seen after the latest release."
    elif age_h <= NEW_HOURS:
        status, text = "new_known", "First seen today, but it matches a known error."
    else:
        status, text = "known", "Seen before."
    return {"status": status, "first_seen_hours": round(age_h, 1), "known_error_match": known, "text": text}


# ---------------------------------------------------------------------------
# Kubernetes context
# ---------------------------------------------------------------------------

_POD_KEYS = ("pod", "pod_name", "k8s.pod.name", "kubernetes.pod.name", "kubernetes.pod_name", "kubernetes_pod_name")
_NS_KEYS = ("namespace", "k8s.namespace.name", "kubernetes.namespace", "kubernetes.namespace_name",
            "kubernetes_namespace")
_CONTAINER_KEYS = ("container", "container_name", "k8s.container.name", "kubernetes.container.name",
                   "kubernetes.container_name")
_NODE_KEYS = ("node", "node_name", "k8s.node.name", "kubernetes.node.name", "kubernetes.host")
_POD_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?-[a-z0-9]{5,10}-[a-z0-9]{5}$")
K8S_EVENTS = [
    ("OOMKilled", re.compile(r"OOMKilled|out of memory: killed process|memory cgroup out of memory", re.I)),
    ("CrashLoopBackOff", re.compile(r"CrashLoopBackOff|back-off restarting failed container", re.I)),
    ("Restart", re.compile(r"\b(container|pod) (restarted|restarting)\b|restartCount|restart(ed)? count", re.I)),
    ("Probe failed", re.compile(r"(liveness|readiness|startup) probe failed", re.I)),
    ("Evicted", re.compile(r"\bevicted\b|the node was low on resource", re.I)),
    ("ImagePull", re.compile(r"ErrImagePull|ImagePullBackOff", re.I)),
    ("Started", re.compile(r"\bStarted\b.*\b(Application|server)\b|listening on port|Tomcat started", re.I)),
]
_RESTART_COUNT = re.compile(r"restartCount[=:\s]+(\d+)", re.I)


def _pick(attrs: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = attrs.get(k)
        if v:
            return str(v)
    labels = attrs.get("labels") or attrs.get("kubernetes") or {}
    if isinstance(labels, dict):
        for k in keys:
            v = labels.get(k.split(".")[-1])
            if v:
                return str(v)
    return None


def k8s_fields(row: dict[str, Any]) -> dict[str, str]:
    attrs = json.loads(row["attrs"]) if row.get("attrs") else {}
    out = {"pod": _pick(attrs, _POD_KEYS), "namespace": _pick(attrs, _NS_KEYS),
           "container": _pick(attrs, _CONTAINER_KEYS), "node": _pick(attrs, _NODE_KEYS)}
    host = row.get("host") or attrs.get("host")
    if not out["pod"] and host and _POD_RE.match(str(host)):
        out["pod"] = str(host)  # pod name used as host name (common in container logs)
    return {k: v for k, v in out.items() if v}


def k8s_context(engine: "Engine", c: dict[str, Any], before_min: int = 30, after_min: int = 30) -> dict[str, Any]:
    """Pods, namespace, restarts and OOMKilled events for the incident's service around its first error."""
    start, end = c["first_seen"] - before_min * 60, max(c["last_seen"], c["first_seen"]) + after_min * 60
    rows = engine.store.query("SELECT id, ts, level, message, attrs, version, cluster_id FROM events "
                              "WHERE service = ? AND ts BETWEEN ? AND ? ORDER BY ts LIMIT 20000",
                              (c["service"], start, end))
    pods: dict[str, dict[str, Any]] = {}
    namespaces: set[str] = set()
    events: list[dict[str, Any]] = []
    for r in rows:
        f = k8s_fields(r)
        if f.get("namespace"):
            namespaces.add(f["namespace"])
        pod = f.get("pod")
        if pod:
            p = pods.setdefault(pod, {"pod": pod, "namespace": f.get("namespace"), "node": f.get("node"),
                                      "first": r["ts"], "last": r["ts"], "errors": 0, "version": r["version"],
                                      "restarts": 0, "oomkilled": 0})
            p["last"] = r["ts"]
            p["version"] = r["version"] or p["version"]
            if r["cluster_id"] == c["cluster_id"]:
                p["errors"] += 1
        rc = _RESTART_COUNT.search(r["message"] or "")
        if pod and rc:
            p["max_rc"] = max(p.get("max_rc", 0), int(rc.group(1)))
        for kind, rx in K8S_EVENTS:
            if rx.search(r["message"] or ""):
                if kind == "Started" and not pod:
                    break
                events.append({"ts": from_epoch(r["ts"]).isoformat(), "kind": kind, "pod": pod,
                               "message": (r["message"] or "")[:240], "id": f"log:{r['id']}"})
                if pod and kind in ("OOMKilled", "Restart"):  # back-off events repeat; they are not restarts
                    pods[pod]["restarts"] += 1
                if pod and kind == "OOMKilled":
                    pods[pod]["oomkilled"] += 1
                break
    # a pod replaced by a new one during the window counts as a restart / rollout
    for p in pods.values():
        if "max_rc" in p:  # Kubernetes' own restartCount beats counting events
            p["restarts"] = p.pop("max_rc")
        p["first"] = from_epoch(p["first"]).isoformat()
        p["last"] = from_epoch(p["last"]).isoformat()
    pod_list = sorted(pods.values(), key=lambda p: (-p["errors"], p["first"]))
    oom = sum(1 for e in events if e["kind"] == "OOMKilled")
    restarts = (sum(p["restarts"] for p in pods.values())
                + sum(1 for e in events if not e["pod"] and e["kind"] in ("OOMKilled", "Restart")))
    erroring = [p for p in pod_list if p["errors"]]
    if not pod_list:
        summary = "No Kubernetes fields (pod, namespace) in these logs."
    else:
        bits = [f"{len(erroring)} of {len(pod_list)} pod{'s' if len(pod_list) != 1 else ''} logged this error"]
        if namespaces:
            bits.append(f"namespace {', '.join(sorted(namespaces))}")
        bits.append(f"{restarts} restart{'s' if restarts != 1 else ''}" + (f", {oom} OOMKilled" if oom else ""))
        if len(erroring) == 1 and len(pod_list) > 1:
            bits.append(f"only {erroring[0]['pod']} is affected: suspect that pod or its node")
        summary = "; ".join(bits) + "."
    return {"available": bool(pod_list), "namespaces": sorted(namespaces), "pods": pod_list[:12],
            "events": events[:30], "restarts": restarts, "oomkilled": oom, "summary": summary}


# ---------------------------------------------------------------------------
# Deep links back to the source platform
# ---------------------------------------------------------------------------

def _source_entry(engine: "Engine", name: str) -> dict[str, Any]:
    return next((e for e in engine.settings.sources if (e.get("name") or e.get("type")) == name), {})


def native_query(source_type: str, entry: dict[str, Any], row: dict[str, Any]) -> str | None:
    """The search that finds this line (or its request) on the source platform."""
    svc, trace = row.get("service"), row.get("trace_id")
    if source_type == "splunk":
        idx = entry.get("index") or entry.get("indexes") or []
        idx = [idx] if isinstance(idx, str) else list(idx)
        sf = entry.get("service_field") or "service"
        scope = (f"({' OR '.join(f'index={i}' for i in idx)}) " if idx else "")
        return f'search {scope}{sf}="{svc}"' + (f' "{trace}"' if trace else "")
    if source_type == "elasticsearch":
        sf = entry.get("service_field") or "service.name"
        tf = entry.get("trace_field") or "trace.id"
        return f'{sf}:"{svc}"' + (f' and {tf}:"{trace}"' if trace else "")
    if source_type == "loki":
        sel = str(entry.get("selector") or "").strip()
        inner = sel[1:-1].strip() if sel.startswith("{") and sel.endswith("}") else ""
        lbl = entry.get("service_label") or "service"
        return "{" + ", ".join(x for x in (inner, f'{lbl}="{svc}"') if x) + "}" + (f' |= "{trace}"' if trace else "")
    return None


def deep_link(engine: "Engine", row: dict[str, Any], minutes: int = 5) -> dict[str, Any] | None:
    """URL that opens the line's search in the platform's own UI, when the source has ``web_url`` set."""
    stype, name = row.get("source_type") or "", row.get("source") or ""
    entry = _source_entry(engine, name)
    q = native_query(stype, entry, row)
    if q is None:
        return None
    web = (entry.get("web_url") or "").rstrip("/")
    ts = row["ts"] if isinstance(row["ts"], (int, float)) else to_epoch(datetime.fromisoformat(row["ts"]))
    t0, t1 = ts - minutes * 60, ts + minutes * 60
    url = None
    if web and stype == "splunk":
        url = f"{web}/en-US/app/search/search?q={quote(q)}&earliest={t0:.0f}&latest={t1:.0f}"
    elif web and stype == "elasticsearch":
        iso = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
        url = (f"{web}/app/discover#/?_g=(time:(from:'{iso(t0)}',to:'{iso(t1)}'))"
               f"&_a=(query:(language:kuery,query:'{quote(q.replace(chr(39), chr(92) + chr(39)))}'))")
    elif web and stype == "loki":
        left = json.dumps({"datasource": entry.get("grafana_datasource", "loki"),
                           "queries": [{"refId": "A", "expr": q}],
                           "range": {"from": str(int(t0 * 1000)), "to": str(int(t1 * 1000))}})
        url = f"{web}/explore?orgId=1&left={quote(left)}"
    platform = {"splunk": "Splunk", "elasticsearch": "Kibana", "loki": "Grafana"}[stype]
    return {"platform": platform, "query": q, "url": url, "language":
            {"splunk": "SPL", "elasticsearch": "KQL", "loki": "LogQL"}[stype]}


# ---------------------------------------------------------------------------
# One-line facts
# ---------------------------------------------------------------------------

def deployment_marker(c: dict[str, Any], deployment: Any, new_since_deploy: bool) -> str | None:
    if not deployment:
        return None
    dep_ts = to_epoch(deployment.time)
    first = c["first_seen"]
    mins = (first - dep_ts) / 60
    if mins < 0:
        return None
    when = f"{mins:.0f} minute{'s' if round(mins) != 1 else ''}" if mins < 120 else f"{mins / 60:.1f} hours"
    tail = "" if new_since_deploy else " (it was also seen before that release)"
    return f"The error started {when} after release {deployment.version} of {deployment.service}{tail}."


def similar_summary(incidents: list[dict[str, Any]]) -> dict[str, Any] | None:
    close = [i for i in incidents if (i.get("relevance") or 0) >= 0.5]
    if not close:
        return None
    times = [i["minutes_to_resolve"] for i in close if i.get("minutes_to_resolve") is not None]
    best = close[0]
    text = f"Fixed {len(close)} time{'s' if len(close) != 1 else ''} before"
    if times:
        text += f"; the fix took {_fmt_min(statistics.median(times))} (median)"
        if len(times) > 1:
            text += f", between {_fmt_min(min(times))} and {_fmt_min(max(times))}"
    text += f". Closest: {best['id']} - {best['title']}"
    if best.get("resolution"):
        text += f". What fixed it: {best['resolution'].strip().rstrip('.')}."
    return {"count": len(close), "median_minutes": statistics.median(times) if times else None,
            "min_minutes": min(times) if times else None, "max_minutes": max(times) if times else None,
            "closest": best["id"], "text": text}


def merged_timeline(engine: "Engine", detail: dict[str, Any], k8s: dict[str, Any], limit: int = 80) -> dict[str, Any]:
    """One ordered timeline of the incident across services and log platforms.

    It holds this signature's lines, the lines of the correlated signatures in the other services, the
    deployments, and Kubernetes events, all around the first error. A burst of one signature in one service
    (no gap over 2 minutes) is one entry with a count and first/last time, so 500 identical lines read as one step.
    """
    cluster = detail["cluster"]
    hops = detail["correlation"].get("hops") or []
    relation = {h["service"]: h.get("relation") for h in hops if h.get("service")}
    relation.setdefault(cluster["service"], "this service")
    ids = {cluster["cluster_id"]} | {cid for h in hops for cid in (h.get("clusters") or {})}
    starts = [datetime.fromisoformat(h["first_error_at"]).timestamp() for h in hops if h.get("first_error_at")]
    c = engine.store.one("SELECT first_seen, last_seen FROM clusters WHERE cluster_id = ?", (cluster["cluster_id"],))
    anchor = min(starts) if starts else c["first_seen"]
    lo = anchor - 120
    hi = min(anchor + 30 * 60, max(c["last_seen"], anchor) + 60)
    rows = engine.store.query(
        f"SELECT id, ts, level, service, message, source, source_type, trace_id, cluster_id FROM events "
        f"WHERE cluster_id IN ({','.join('?' * len(ids))}) AND ts >= ? AND ts <= ? ORDER BY ts, id LIMIT 5000",
        [*sorted(ids), lo, hi])
    entries: list[dict[str, Any]] = []
    open_: dict[tuple[str, str], tuple[dict[str, Any], float]] = {}  # (service, signature) -> (entry, last ts)
    for r in rows:
        key = (r["service"], r["cluster_id"])
        hit = open_.get(key)
        if hit and r["ts"] - hit[1] <= 120:  # same burst: fold into its entry
            hit[0]["count"] += 1
            hit[0]["last_ts"] = from_epoch(r["ts"]).isoformat()
            open_[key] = (hit[0], r["ts"])
            continue
        if len(entries) >= limit:
            break
        entries.append({"ts": from_epoch(r["ts"]).isoformat(), "kind": "log", "service": r["service"],
                        "relation": relation.get(r["service"], "related"), "level": r["level"],
                        "source": r["source"], "source_type": r["source_type"], "cluster_id": r["cluster_id"],
                        "id": f"log:{r['id']}", "text": (r["message"] or "")[:240], "count": 1, "last_ts": None,
                        "link": deep_link(engine, r)})
        open_[key] = (entries[-1], r["ts"])
    for d in engine.store.query("SELECT service, version, previous_version, ts, source FROM deployments "
                                "WHERE ts >= ? AND ts <= ?", (lo - 30 * 60, hi)):
        if d["service"] in relation:
            entries.append({"ts": from_epoch(d["ts"]).isoformat(), "kind": "deploy", "service": d["service"],
                            "relation": relation.get(d["service"]), "level": None, "source": d["source"],
                            "source_type": None, "cluster_id": None,
                            "id": f"deploy:{d['service']}:{d['version']}", "count": 1, "last_ts": None, "link": None,
                            "text": f"Deployed {d['version']}" + (f" (was {d['previous_version']})"
                                                                  if d["previous_version"] else "")})
    for e in k8s.get("events") or []:
        if lo - 30 * 60 <= datetime.fromisoformat(e["ts"]).timestamp() <= hi:
            entries.append({"ts": e["ts"], "kind": "k8s", "service": cluster["service"], "relation": "this service",
                            "level": None, "source": None, "source_type": None, "cluster_id": None, "id": e["id"],
                            "count": 1, "last_ts": None, "link": None,
                            "text": f"{e['kind']}" + (f" {e['pod']}" if e.get("pod") else "") + f": {e['message'][:160]}"})
    entries.sort(key=lambda x: (x["ts"], {"deploy": 0, "k8s": 1, "log": 2}[x["kind"]]))
    first = entries[0]["ts"] if entries else None
    for x in entries:
        x["offset_s"] = round(datetime.fromisoformat(x["ts"]).timestamp() - datetime.fromisoformat(first).timestamp(), 1)
    return {"entries": entries, "services": sorted({x["service"] for x in entries}),
            "platforms": sorted({x["source_type"] for x in entries if x["source_type"]}),
            "start": from_epoch(lo).isoformat(), "end": from_epoch(hi).isoformat(),
            "truncated": len(rows) == 5000 or sum(1 for x in entries if x["kind"] == "log") >= limit}


def workspace_extras(engine: "Engine", detail: dict[str, Any], guide: "ResolutionGuide | None",
                     deployment: Any) -> dict[str, Any]:
    """Everything above for one incident; added to cluster_detail."""
    c = engine.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (detail["cluster"]["cluster_id"],))
    services = {detail["cluster"]["service"]} | {h.get("service") for h in detail["correlation"].get("hops") or []
                                                 if h.get("service")}
    band = guide.confidence.band if guide and guide.confidence else None
    weakest = guide.confidence.weakest if guide and guide.confidence else ""
    links = {}
    for ln in detail["lines"]:
        row = engine.store.one("SELECT id, ts, service, trace_id, source, source_type FROM events WHERE id = ?",
                               (int(ln["id"].split(":")[1]),)) if str(ln["id"]).startswith("log:") else None
        if row:
            dl = deep_link(engine, row)
            if dl:
                links[ln["id"]] = dl
    k8s = k8s_context(engine, c)
    return {
        "timeline": merged_timeline(engine, detail, k8s),
        "sla": sla_risk(engine, c, guide, len(services)),
        "routing": route(engine, c["service"], band, weakest),
        "novelty": novelty(engine, c, guide, detail["new_since_deploy"]),
        "k8s": k8s,
        "deployment_marker": deployment_marker(c, deployment, detail["new_since_deploy"]),
        "similar": similar_summary(detail["incidents"]),
        "links": links,
        "client": engine.service_client(c["service"]),
    }
