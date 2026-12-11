"""Global operations overview and work queues.

* Heatmap of error volume by client, application, environment or cloud, over time.
* New versus known errors over time (a signature is "new" in its first 24 hours).
* Top recurring signatures across every source, with how many days each was seen.
* SLA risk: open incidents on track, at risk or likely to breach, and the oldest ones.
* Queues: incidents grouped by who should act (confidence-based routing).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING, Any

from error_log_analyzer.ops.workspace import NEW_HOURS, route, sla_risk
from error_log_analyzer.models import LEVEL_RANK
from error_log_analyzer.store import from_epoch, to_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine

DIMS = {"client": "tenant", "service": "service", "env": "env", "cloud": "cloud"}
UNSET = {"client": "Unassigned client", "service": "unknown", "env": "unknown env", "cloud": "unknown cloud"}


def _in(col: str, values: set[str] | None) -> tuple[str, list[Any]]:
    if values is None:
        return "", []
    if not values:
        return " AND 1 = 0", []
    return f" AND {col} IN ({','.join('?' * len(values))})", sorted(values)


def heatmap(engine: "Engine", dim: str = "client", window_minutes: int = 60, buckets: int = 12,
            scope: set[str] | None = None) -> dict[str, Any]:
    col = DIMS.get(dim, "tenant")
    now = to_epoch(engine.now())
    start = now - window_minutes * 60
    width = window_minutes * 60 / buckets
    where, params = _in("service", scope)
    rows = engine.store.query(
        f"SELECT {col} AS k, CAST((ts - ?) / ? AS INTEGER) AS b, COUNT(*) AS n, "
        f"SUM(CASE WHEN level_rank >= ? THEN 1 ELSE 0 END) AS crit FROM events "
        f"WHERE ts >= ? AND level_rank >= ?{where} GROUP BY k, b",
        [start, width, LEVEL_RANK["FATAL"], start, LEVEL_RANK["ERROR"], *params])
    grid: dict[str, list[int]] = defaultdict(lambda: [0] * buckets)
    crit: dict[str, int] = defaultdict(int)
    for r in rows:
        key = r["k"] or UNSET[dim]
        if 0 <= r["b"] < buckets:
            grid[key][r["b"]] += r["n"]
        crit[key] += r["crit"] or 0
    out = [{"key": k, "label": k, "counts": v, "total": sum(v), "critical": crit[k]} for k, v in grid.items()]
    out.sort(key=lambda r: -r["total"])
    return {"dim": dim, "rows": out, "max": max((max(r["counts"]) for r in out), default=0),
            "buckets": [from_epoch(start + i * width).isoformat() for i in range(buckets)]}


def new_vs_known(engine: "Engine", window_minutes: int = 60, buckets: int = 12,
                 scope: set[str] | None = None) -> dict[str, list[int]]:
    """Per bucket: error events whose signature was first seen within 24 h of the event (new), and the rest."""
    now = to_epoch(engine.now())
    start = now - window_minutes * 60
    width = window_minutes * 60 / buckets
    where, params = _in("e.service", scope)
    rows = engine.store.query(
        "SELECT CAST((e.ts - ?) / ? AS INTEGER) AS b, "
        "SUM(CASE WHEN e.ts - c.first_seen <= ? THEN 1 ELSE 0 END) AS new, COUNT(*) AS n "
        "FROM events e JOIN clusters c ON c.cluster_id = e.cluster_id "
        f"WHERE e.ts >= ? AND e.level_rank >= ?{where} GROUP BY b",
        [start, width, NEW_HOURS * 3600, start, LEVEL_RANK["WARN"], *params])
    new, known = [0] * buckets, [0] * buckets
    for r in rows:
        if 0 <= r["b"] < buckets:
            new[r["b"]] += r["new"] or 0
            known[r["b"]] += (r["n"] or 0) - (r["new"] or 0)
    return {"new": new, "known": known}


def _days_seen(engine: "Engine", ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    rows = engine.store.query(
        f"SELECT cluster_id, COUNT(DISTINCT minute / 1440) AS d FROM cluster_minutes "
        f"WHERE cluster_id IN ({','.join('?' * len(ids))}) GROUP BY cluster_id", ids)
    return {r["cluster_id"]: r["d"] for r in rows}


def scoped_clusters(engine: "Engine", window_minutes: int, scope: set[str] | None) -> list[dict[str, Any]]:
    rows = engine.list_clusters(window_minutes=window_minutes)
    return rows if scope is None else [r for r in rows if r["service"] in scope]


def sla_rows(engine: "Engine", rows: list[dict[str, Any]], open_minutes: int = 30) -> list[dict[str, Any]]:
    """SLA risk for clusters still active (an event in the last ``open_minutes``)."""
    now = to_epoch(engine.now())
    out = []
    for r in rows:
        last = to_epoch(_dt(r["last_seen"]))
        if now - last > open_minutes * 60:
            continue
        c = engine.store.one("SELECT * FROM clusters WHERE cluster_id = ?", (r["cluster_id"],))
        guide, _ = engine.latest_guide(r["cluster_id"])
        s = sla_risk(engine, c, guide)
        out.append({"cluster_id": r["cluster_id"], "service": r["service"], "client": r.get("client", ""),
                    "severity": r["severity"], "template": r["template"], "age_minutes": s["age_minutes"],
                    "status": s["status"], "summary": s["summary"], "ratio": s["ratio"]})
    return out


def _dt(value: Any) -> datetime:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def overview(engine: "Engine", *, dim: str = "client", window_minutes: int = 60, buckets: int = 12,
             scope: set[str] | None = None) -> dict[str, Any]:
    hm = heatmap(engine, dim, window_minutes, buckets, scope)
    rows = scoped_clusters(engine, window_minutes, scope)
    days = _days_seen(engine, [r["cluster_id"] for r in rows])
    top = sorted(rows, key=lambda r: -r["window_count"])[:10]
    sla = sla_rows(engine, rows)
    counts = {k: sum(1 for s in sla if s["status"] == v) for k, v in
              (("on_track", "on track"), ("at_risk", "at risk"), ("likely_breach", "likely breach"))}
    now = to_epoch(engine.now())
    start = now - window_minutes * 60
    where, params = _in("service", scope)
    errors = engine.store.scalar(f"SELECT COUNT(*) FROM events WHERE ts >= ? AND level_rank >= ?{where}",
                                 [start, LEVEL_RANK["ERROR"], *params], default=0)
    prev = engine.store.scalar(f"SELECT COUNT(*) FROM events WHERE ts >= ? AND ts < ? AND level_rank >= ?{where}",
                               [start - window_minutes * 60, start, LEVEL_RANK["ERROR"], *params], default=0)
    return {
        "window_minutes": window_minutes, "buckets": hm.pop("buckets"), "heatmap": hm,
        "dims_available": list(DIMS),
        "new_vs_known": new_vs_known(engine, window_minutes, buckets, scope),
        "top_signatures": [{"cluster_id": r["cluster_id"], "service": r["service"], "client": r.get("client", ""),
                            "template": r["template"], "count": r["count"], "window_count": r["window_count"],
                            "category": r["category"], "severity": r["severity"], "novelty": r.get("novelty"),
                            "days_seen": days.get(r["cluster_id"], 1)} for r in top],
        "sla": {**counts, "aging": sorted(sla, key=lambda s: -s["age_minutes"])[:8]},
        "high_severity": [{"cluster_id": r["cluster_id"], "service": r["service"], "client": r.get("client", ""),
                           "severity": r["severity"], "template": r["template"], "count": r["window_count"]}
                          for r in rows if r["severity"] in ("P1", "P2")][:10],
        "kpis": {"errors": errors, "errors_prev": prev, "active": len(rows),
                 "new": sum(1 for r in rows if r.get("novelty") == "new"),
                 "p1": sum(1 for r in rows if r["severity"] == "P1"),
                 "p2": sum(1 for r in rows if r["severity"] == "P2"),
                 "clients": len({r.get("client") for r in rows if r.get("client")})},
    }


def queues(engine: "Engine", window_minutes: int = 24 * 60, scope: set[str] | None = None) -> dict[str, list]:
    out: dict[str, list[dict[str, Any]]] = {"act": [], "review": [], "sme": [], "pending": []}
    rows = scoped_clusters(engine, window_minutes, scope)
    sla = {s["cluster_id"]: s for s in sla_rows(engine, rows, open_minutes=window_minutes)}
    for r in rows:
        guide, _ = engine.latest_guide(r["cluster_id"])
        weakest = guide.confidence.weakest if guide and guide.confidence else ""
        rt = route(engine, r["service"], r["band"], weakest)
        s = sla.get(r["cluster_id"])
        out[rt["queue"]].append({**r, "queue": rt["queue"],
                                 "routing": {"queue": rt["queue"], "who": rt["who"], "why": rt["why"],
                                             "label": rt["label"]},
                                 "sla": {"status": s["status"], "summary": s["summary"]} if s else None})
    return out
