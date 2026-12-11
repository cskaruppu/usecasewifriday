"""Shift handover summary and the daily / weekly health report.

Both are built from the stored analysis first (deterministic, every line traceable to a cluster id),
then, when a model is configured, a short narrative is written from that digest only. If the model is
unavailable the evidence-built narrative is used, so the reports always work offline.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from error_log_analyzer.agent.llm import LLMError
from error_log_analyzer.models import LEVEL_RANK
from error_log_analyzer.ops.knowledge import governance
from error_log_analyzer.ops.overview import sla_rows
from error_log_analyzer.ops.workspace import route
from error_log_analyzer.store import from_epoch, to_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine

SEV_LABEL = {"P1": "Critical", "P2": "High", "P3": "Medium", "P4": "Low"}


def _scoped(rows: list[dict[str, Any]], scope: set[str] | None) -> list[dict[str, Any]]:
    return rows if scope is None else [r for r in rows if r["service"] in scope]


def _first_sentence(text: str | None) -> str:
    t = (text or "").strip()
    i = t.find(". ")
    return t if i < 0 else t[:i + 1]


def _narrate(engine: "Engine", kind: str, digest: dict[str, Any], fallback: str) -> tuple[str, str]:
    """(narrative, by). The model sees only the digest (already masked, already computed)."""
    if not engine.llm.available:
        return fallback, "evidence"
    prompt = (f"Write a {kind} for an application support team in 4-6 short sentences of plain English. Use only "
              "the facts in this JSON; cite cluster ids in square brackets like [tpl-0016]; do not invent causes, "
              "numbers or actions; say plainly what needs attention first.\n\n" + json.dumps(digest, default=str)[:12000])
    try:
        reply = engine.llm.complete([{"role": "user", "content": prompt}], purpose=f"report:{kind}", max_tokens=600)
    except LLMError:
        return fallback, "evidence"
    text = reply.text.strip()
    return (text, f"llm:{reply.model or engine.llm.label}") if text else (fallback, "evidence")


# ---------------------------------------------------------------------------
# Shift handover
# ---------------------------------------------------------------------------

def handover(engine: "Engine", hours: float = 8, scope: set[str] | None = None, *, narrate: bool = True) -> dict[str, Any]:
    now = engine.now()
    end = to_epoch(now)
    start = end - hours * 3600
    rows = _scoped(engine.list_clusters(window_minutes=int(hours * 60) + 1), scope)
    sla = {s["cluster_id"]: s for s in sla_rows(engine, rows, open_minutes=int(hours * 60))}
    actions = engine.store.query("SELECT ts, user, action, cluster_id FROM feedback WHERE ts >= ? ORDER BY ts",
                                 (start,))
    handoffs = _handoffs(engine, start)
    open_items, new, quiet = [], [], []
    for r in rows:
        c = engine.store.one("SELECT first_seen, last_seen FROM clusters WHERE cluster_id = ?", (r["cluster_id"],))
        in_shift = engine.store.scalar("SELECT COUNT(*) FROM events WHERE cluster_id = ? AND ts >= ?",
                                       (r["cluster_id"], start), default=0)
        status = ("new" if c["first_seen"] >= start else
                  "quiet" if end - c["last_seen"] > 30 * 60 else "ongoing")
        (new if status == "new" else quiet if status == "quiet" else []).append(r["cluster_id"])
        guide, _ = engine.latest_guide(r["cluster_id"])
        acc = next((a for a in reversed(actions) if a["cluster_id"] == r["cluster_id"] and a["action"] == "accept"),
                   None)
        s = sla.get(r["cluster_id"])
        rt = route(engine, r["service"], r["band"], guide.confidence.weakest if guide and guide.confidence else "")
        open_items.append({
            "cluster_id": r["cluster_id"], "service": r["service"], "client": r.get("client", ""),
            "severity": r["severity"], "label": SEV_LABEL.get(r["severity"], ""), "template": r["template"],
            "status": status, "events_in_shift": in_shift, "sla_status": s["status"] if s else None,
            "sla_summary": s["summary"] if s else None, "queue": rt["queue"], "who": rt["who"],
            "guide_summary": _first_sentence(guide.summary) if guide else None, "band": r["band"],
            "confidence": r["confidence"], "accepted_by": acc["user"] if acc else None,
            "handoffs": handoffs.get(r["cluster_id"], [])})
    sev_order = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
    open_items.sort(key=lambda o: (o["status"] == "quiet", sev_order.get(o["severity"], 9), -o["events_in_shift"]))
    deps = [{"service": d["service"], "version": d["version"], "time": from_epoch(d["ts"]).isoformat()}
            for d in engine.store.query("SELECT * FROM deployments WHERE ts >= ? ORDER BY ts", (start,))
            if scope is None or d["service"] in scope]
    counts = Counter(o["status"] for o in open_items)
    out = {
        "generated_at": now.isoformat(), "shift_start": from_epoch(start).isoformat(), "shift_end": now.isoformat(),
        "hours": hours, "open": open_items, "new": new, "quiet": quiet, "deployments": deps,
        "actions": [{"ts": from_epoch(a["ts"]).isoformat(), "user": a["user"], "action": a["action"],
                     "cluster_id": a["cluster_id"]} for a in actions],
        "counts": {"open": len(open_items), "new": counts["new"], "ongoing": counts["ongoing"],
                   "quiet": counts["quiet"], "at_risk": sum(1 for o in open_items if o["sla_status"] in
                                                            ("at risk", "likely breach"))},
    }
    fallback = _handover_text(out)
    out["narrative"], out["by"] = _narrate(engine, "shift handover", _digest(out), fallback) if narrate else \
        (fallback, "evidence")
    out["markdown"] = handover_markdown(out)
    return out


def _handoffs(engine: "Engine", since: float) -> dict[str, list[dict[str, Any]]]:
    try:
        rows = engine.store.query("SELECT cluster_id, target, ref, url, status FROM handoffs WHERE ts >= ?", (since,))
    except Exception:  # noqa: BLE001 - table exists only once a hand-off target was used
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r["cluster_id"], []).append({k: r[k] for k in ("target", "ref", "url", "status")})
    return out


def _digest(h: dict[str, Any]) -> dict[str, Any]:
    return {"shift_hours": h["hours"], "counts": h["counts"], "deployments": h["deployments"],
            "open": [{k: o[k] for k in ("cluster_id", "service", "severity", "status", "events_in_shift", "sla_status",
                                        "queue", "guide_summary", "accepted_by")} for o in h["open"][:15]]}


def _handover_text(h: dict[str, Any]) -> str:
    c = h["counts"]
    if not h["open"]:
        return f"Quiet shift: no error signatures in the last {h['hours']:g} hours."
    parts = [f"{c['open']} open signature{'s' if c['open'] != 1 else ''} this shift: {c['new']} new, "
             f"{c['ongoing']} ongoing, {c['quiet']} gone quiet."]
    top = [o for o in h["open"] if o["status"] != "quiet"][:3]
    for o in top:
        bits = f"{o['severity']} {o['service']} [{o['cluster_id']}]: {o['guide_summary'] or o['template'][:90]}"
        if o["sla_status"] in ("at risk", "likely breach"):
            bits += f" SLA {o['sla_status']}."
        if o["accepted_by"]:
            bits += f" Guide accepted by {o['accepted_by']}."
        elif o["queue"] == "sme":
            bits += f" Waiting for {o['who']}."
        parts.append(bits)
    if h["deployments"]:
        parts.append("Releases this shift: " + ", ".join(f"{d['service']} {d['version']}" for d in h["deployments"])
                     + ".")
    if c["at_risk"]:
        parts.append(f"{c['at_risk']} incident{'s' if c['at_risk'] != 1 else ''} at risk of breaching SLA: "
                     "take these first.")
    return " ".join(parts)


def handover_markdown(h: dict[str, Any]) -> str:
    lines = [f"# Shift handover - {h['shift_start'][:16]} to {h['shift_end'][:16]} UTC", "",
             f"_Generated {h['generated_at'][:19]} UTC ({h['by']})._", "", h["narrative"], "",
             "| Status | Sev | Service | Signature | Events | SLA | Next owner |", "|---|---|---|---|---|---|---|"]
    for o in h["open"]:
        lines.append(f"| {o['status']} | {o['severity']} | {o['service']} | {o['cluster_id']}: "
                     f"{o['template'][:70].replace('|', '/')} | {o['events_in_shift']} | {o['sla_status'] or '-'} | "
                     f"{o['who'] or '-'} |")
    if h["deployments"]:
        lines += ["", "## Releases", *[f"- {d['time'][:16]} {d['service']} {d['version']}" for d in h["deployments"]]]
    if h["actions"]:
        lines += ["", "## Actions taken", *[f"- {a['ts'][:16]} {a['user']} {a['action']} {a['cluster_id']}"
                                             for a in h["actions"]]]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Daily / weekly health report
# ---------------------------------------------------------------------------

def health(engine: "Engine", period: str = "day", scope: set[str] | None = None, *, narrate: bool = True) -> dict[str, Any]:
    span = timedelta(days=7 if period == "week" else 1)
    now = engine.now()
    end, start = to_epoch(now), to_epoch(now - span)
    minutes = int(span.total_seconds() // 60)
    rows = _scoped(engine.list_clusters(window_minutes=minutes, limit=1000), scope)
    ids = [r["cluster_id"] for r in rows]
    days = {}
    if ids:
        days = {r["cluster_id"]: r["d"] for r in engine.store.query(
            f"SELECT cluster_id, COUNT(DISTINCT minute / 1440) AS d FROM cluster_minutes WHERE cluster_id IN "
            f"({','.join('?' * len(ids))}) GROUP BY cluster_id", ids)}
    recurring = sorted([{"cluster_id": r["cluster_id"], "service": r["service"], "client": r.get("client", ""),
                         "template": r["template"], "days_seen": days.get(r["cluster_id"], 1), "events": r["count"],
                         "category": r["category"]} for r in rows],
                       key=lambda r: (-r["days_seen"], -r["events"]))[:10]
    causes: dict[str, dict[str, Any]] = {}
    bands = Counter()
    scores = []
    for r in rows:
        guide, _ = engine.latest_guide(r["cluster_id"])
        if guide and guide.confidence:
            bands[guide.confidence.band] += 1
            scores.append(guide.confidence.score)
        kb = next((s for s in (guide.sources if guide else []) if s.startswith("KB-")), None)
        key = kb or (guide.probable_root_cause if guide and guide.probable_root_cause else None)
        if not key:
            continue
        label = engine.articles[kb].title if kb and kb in engine.articles else _first_sentence(key)[:140]
        cz = causes.setdefault(key, {"cause": label, "kb_id": kb, "clusters": 0, "events": 0})
        cz["clusters"] += 1
        cz["events"] += r["count"]
    cats = Counter()
    cat_events = Counter()
    for r in rows:
        cats[r["category"]] += 1
        cat_events[r["category"]] += r["count"]
    fb = engine.store.query("SELECT action FROM feedback WHERE ts >= ?", (start,))
    rated = [f for f in fb if f["action"] in ("accept", "reject", "correct")]
    accepted = sum(1 for f in rated if f["action"] == "accept")
    gov = governance(engine, minutes)
    sla = sla_rows(engine, rows, open_minutes=minutes)
    where, params = ("", []) if scope is None else (f" AND service IN ({','.join('?' * len(scope))})", sorted(scope))
    err = lambda a, b: engine.store.scalar(  # noqa: E731
        f"SELECT COUNT(*) FROM events WHERE ts >= ? AND ts < ? AND level_rank >= ?{where}",
        [a, b, LEVEL_RANK["ERROR"], *params], default=0)
    out = {
        "period": period, "start": from_epoch(start).isoformat(), "end": now.isoformat(),
        "generated_at": now.isoformat(), "recurring": recurring,
        "top_causes": sorted(causes.values(), key=lambda c: -c["events"])[:8],
        "categories": [{"category": k, "clusters": v, "events": cat_events[k]} for k, v in cats.most_common()],
        "knowledge_gaps": {"no_match": gov["no_match"][:10], "outdated": gov["outdated"][:10],
                           "missing_runbooks": gov["missing_runbooks"]},
        "confidence": {"high": bands["high"], "medium": bands["medium"], "low": bands["low"],
                       "avg": round(sum(scores) / len(scores), 3) if scores else None},
        "feedback": {"rated": len(rated), "accepted": accepted, "rate": round(accepted / len(rated), 3) if rated else None},
        "sla": {k: sum(1 for s in sla if s["status"] == v) for k, v in
                (("on_track", "on track"), ("at_risk", "at risk"), ("likely_breach", "likely breach"))},
        "errors": {"this_period": err(start, end), "previous_period": err(start - span.total_seconds(), start)},
    }
    fallback = _health_text(out)
    digest = {k: out[k] for k in ("period", "errors", "confidence", "feedback", "sla")} | {
        "recurring": recurring[:5], "top_causes": out["top_causes"][:5],
        "gaps": {k: len(v) for k, v in out["knowledge_gaps"].items()}}
    out["narrative"], out["by"] = _narrate(engine, "daily health report" if period == "day" else "weekly health report", digest,
                                           fallback) if narrate else (fallback, "evidence")
    out["markdown"] = health_markdown(out)
    return out


def _health_text(h: dict[str, Any]) -> str:
    e = h["errors"]
    word = "today" if h["period"] == "day" else "this week"
    trend = ""
    if e["previous_period"]:
        ch = (e["this_period"] - e["previous_period"]) / e["previous_period"]
        trend = f" ({ch:+.0%} on the previous {h['period']})"
    parts = [f"{e['this_period']} errors {word}{trend}."]
    if h["recurring"]:
        r = h["recurring"][0]
        parts.append(f"Most persistent: {r['service']} [{r['cluster_id']}] seen on {r['days_seen']} day"
                     f"{'s' if r['days_seen'] != 1 else ''}, {r['events']} events.")
    if h["top_causes"]:
        c = h["top_causes"][0]
        parts.append(f"Top root cause: {c['cause']} ({c['clusters']} signature{'s' if c['clusters'] != 1 else ''}, "
                     f"{c['events']} events).")
    g = h["knowledge_gaps"]
    gaps = [f"{len(g['no_match'])} signatures with no knowledge match" if g["no_match"] else "",
            f"{len(g['outdated'])} outdated articles" if g["outdated"] else "",
            f"{len(g['missing_runbooks'])} applications without a runbook" if g["missing_runbooks"] else ""]
    gaps = [x for x in gaps if x]
    if gaps:
        parts.append("Knowledge gaps: " + "; ".join(gaps) + ".")
    if h["feedback"]["rated"]:
        parts.append(f"Engineers accepted {h['feedback']['accepted']} of {h['feedback']['rated']} rated guides.")
    return " ".join(parts)


def health_markdown(h: dict[str, Any]) -> str:
    title = "Daily" if h["period"] == "day" else "Weekly"
    lines = [f"# {title} health report - {h['start'][:10]} to {h['end'][:10]}", "",
             f"_Generated {h['generated_at'][:19]} UTC ({h['by']})._", "", h["narrative"], "",
             "## Recurring failures", "", "| Signature | Service | Days | Events | Category |", "|---|---|---|---|---|"]
    lines += [f"| {r['cluster_id']}: {r['template'][:70].replace('|', '/')} | {r['service']} | {r['days_seen']} | "
              f"{r['events']} | {r['category']} |" for r in h["recurring"]]
    lines += ["", "## Top root causes", ""]
    lines += [f"- {c['cause']}{' (' + c['kb_id'] + ')' if c['kb_id'] else ''}: {c['clusters']} signatures, "
              f"{c['events']} events" for c in h["top_causes"]] or ["- none identified"]
    g = h["knowledge_gaps"]
    lines += ["", "## Knowledge gaps", ""]
    lines += [f"- No knowledge match: {x['service']} {x['cluster_id']}" for x in g["no_match"]]
    lines += [f"- Outdated: {x['id']} {x['title']} - {x['reason']}" for x in g["outdated"]]
    lines += [f"- Missing runbook: {x['service']} - {x['reason']}" for x in g["missing_runbooks"]]
    c = h["confidence"]
    lines += ["", "## Confidence and feedback", "",
              f"- Guides: {c['high']} high, {c['medium']} medium, {c['low']} low confidence",
              f"- Feedback: {h['feedback']['accepted']} accepted of {h['feedback']['rated']} rated",
              f"- SLA: {h['sla']['on_track']} on track, {h['sla']['at_risk']} at risk, "
              f"{h['sla']['likely_breach']} likely breach"]
    return "\n".join(lines) + "\n"

