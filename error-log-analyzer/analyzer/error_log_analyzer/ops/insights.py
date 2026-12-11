"""Insights beyond the basics: diagnosis time with and without AI, accuracy and calibration over time,
and anonymised failure patterns shared across clients.

Every number is computed from recorded activity; where a baseline is not like-for-like the ``basis``
field says what it is, so nobody mistakes an estimate for a measurement.
"""

from __future__ import annotations

import hashlib
import re
import statistics
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from error_log_analyzer.store import from_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine


def _median(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 1) if xs else None


def diagnosis_time(engine: "Engine") -> dict[str, Any]:
    """With AI: first error -> accepted guide (measured). Without AI: engineers' own estimates when given,
    else historical incidents' open -> resolve time (a different, longer measure; labelled as such)."""
    rows = engine.store.query("SELECT f.ts, f.manual_minutes, c.first_seen, c.category FROM feedback f "
                              "JOIN clusters c USING(cluster_id) WHERE f.action = 'accept'")
    wall = engine.settings.engine.clock == "wall"
    with_ai = [max(0.0, (r["ts"] - r["first_seen"]) / 60) for r in rows] if wall else []
    manual = [r["manual_minutes"] for r in rows if r["manual_minutes"] is not None]
    hist = [i.minutes_to_resolve for i in engine.incidents.values() if i.minutes_to_resolve is not None]
    if manual:
        without = {"median_minutes": _median(manual), "n": len(manual),
                   "basis": "engineers' estimates of the time without the guide (asked when they accept one)"}
    else:
        without = {"median_minutes": _median(hist), "n": len(hist),
                   "basis": "past incidents, opened to resolved (includes the fix, so it overstates diagnosis)"}
    with_basis = ("first error to accepted guide, measured" if wall else
                  "not measured: the sample-data clock is not wall time")
    by_cat: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"with": [], "without": []})
    if wall:
        for r in rows:
            by_cat[r["category"]]["with"].append(max(0.0, (r["ts"] - r["first_seen"]) / 60))
    for r in rows:
        if r["manual_minutes"] is not None:
            by_cat[r["category"]]["without"].append(r["manual_minutes"])
    if not manual:
        for i in engine.incidents.values():
            if i.minutes_to_resolve is not None and i.category:
                by_cat[i.category]["without"].append(i.minutes_to_resolve)
    return {"with_ai": {"median_minutes": _median(with_ai), "n": len(with_ai), "basis": with_basis},
            "without_ai": without,
            "by_category": sorted([{"category": k, "with_ai": _median(v["with"]), "without_ai": _median(v["without"])}
                                   for k, v in by_cat.items()], key=lambda r: r["category"] or "")}


def accuracy_over_time(engine: "Engine", days: int = 30) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Per day: acceptance and classification accuracy (a correction means the category was wrong), and per
    confidence band the share accepted next to the average confidence the band claimed (calibration)."""
    rows = engine.store.query("SELECT action, band, score, ts FROM feedback WHERE action IN "
                              "('accept', 'reject', 'correct') ORDER BY ts")
    per_day: dict[str, dict[str, int]] = defaultdict(lambda: {"accept": 0, "reject": 0, "correct": 0})
    per_band: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        day = from_epoch(r["ts"]).date().isoformat()
        per_day[day][r["action"]] += 1
        if r["band"]:
            per_band[(day, r["band"])].append(r)
    acc = []
    for day in sorted(per_day)[-days:]:
        d = per_day[day]
        rated = sum(d.values())
        acc.append({"day": day, "rated": rated, "accepted": d["accept"], "corrected": d["correct"],
                    "rejected": d["reject"], "accuracy": round(1 - d["correct"] / rated, 3),
                    "acceptance": round(d["accept"] / rated, 3)})
    cal = []
    for (day, band), rs in sorted(per_band.items()):
        scores = [r["score"] for r in rs if r["score"] is not None]
        cal.append({"day": day, "band": band, "rated": len(rs),
                    "accepted_rate": round(sum(1 for r in rs if r["action"] == "accept") / len(rs), 3),
                    "avg_confidence": round(sum(scores) / len(scores), 3) if scores else None})
    return acc, cal


# ---------------------------------------------------------------------------
# Cross-client patterns (anonymised)
# ---------------------------------------------------------------------------

_NOISE = re.compile(r"<[A-Z_*]+>|\b[\w-]+-(api|service|gateway|db)\b|\d+")


def pattern_key(engine: "Engine", c: dict[str, Any]) -> tuple[str, str]:
    """What makes two failures 'the same' across clients: the known-error article the guide cited, else the
    exception type, else the template with service names and numbers removed."""
    guide, _ = engine.latest_guide(c["cluster_id"])
    kb = next((s for s in (guide.sources if guide else []) if s.startswith("KB-")), None)
    if kb:
        a = engine.articles.get(kb)
        return f"kb:{kb}", a.title if a else kb
    if c.get("exception_type"):
        return f"exc:{c['exception_type']}", c["exception_type"]
    words = " ".join(_NOISE.sub(" ", c["template"]).split()[:8]).lower()
    return f"tpl:{words}", words


def _anon(salt: str, client: str) -> str:
    return "Client ●" + hashlib.sha256(f"{salt}|{client}".encode()).hexdigest()[:4].upper()


def cross_client(engine: "Engine", user_tenants: tuple[str, ...] | None = None,
                 window_minutes: int = 7 * 24 * 60) -> dict[str, Any]:
    cfg = engine.settings.cross_client
    note = ("Off. Sharing failure patterns across clients needs each client's contract approval; switch it on "
            "with cross_client.enabled and list the approving clients in cross_client.participants.")
    if not cfg.enabled:
        return {"enabled": False, "participants": [], "note": note, "patterns": []}
    allowed = set(cfg.participants)
    salt = engine.settings.security.jwt_secret
    sees_all = not user_tenants or "*" in user_tenants
    mine = set(user_tenants or [])
    groups: dict[str, dict[str, Any]] = {}
    for c in engine.store.query("SELECT * FROM clusters WHERE last_seen >= ?",
                                (engine.now().timestamp() - window_minutes * 60,)):
        client = engine.service_client(c["service"])
        if client not in allowed:
            continue  # only clients whose contracts allow it contribute
        key, label = pattern_key(engine, c)
        g = groups.setdefault(key, {"pattern": label, "category": c["category"], "clients": set(), "clusters": 0,
                                    "events": 0, "example_template": c["template"], "kb": None})
        g["clients"].add(client)
        g["clusters"] += 1
        g["events"] += c["count"]
        if key.startswith("kb:"):
            g["kb"] = key[3:]
    patterns = []
    for g in groups.values():
        if len(g["clients"]) < cfg.min_clients:
            continue
        yours = sorted(g["clients"]) if sees_all else sorted(g["clients"] & mine)
        others = [] if sees_all else sorted(_anon(salt, x) for x in g["clients"] - mine)
        fix = None
        if g["kb"] and g["kb"] in engine.articles:
            a = engine.articles[g["kb"]]
            fix = {"kb_id": a.id, "title": a.title, "first_step": (a.resolution_steps or [""])[0]}
        patterns.append({"pattern": g["pattern"], "category": g["category"], "clients": len(g["clients"]),
                         "your_clients": yours, "other_clients": others, "clusters": g["clusters"],
                         "events": g["events"], "fix": fix,
                         # raw lines never cross a client boundary; others see the pattern only
                         "example_template": g["example_template"] if (sees_all or yours) else None})
    patterns.sort(key=lambda p: (-p["clients"], -p["events"]))
    return {"enabled": True, "participants": sorted(allowed) if sees_all else sorted(allowed & mine),
            "note": "Patterns only: counts, the shared signature and the fix that worked. No raw log lines or "
                    "names of other clients are shown.", "patterns": patterns}


def insights_extra(engine: "Engine", user_tenants: tuple[str, ...] | None = None) -> dict[str, Any]:
    acc, cal = accuracy_over_time(engine)
    return {"diagnosis_time": diagnosis_time(engine), "accuracy_over_time": acc, "calibration_over_time": cal,
            "cross_client": cross_client(engine, user_tenants)}
