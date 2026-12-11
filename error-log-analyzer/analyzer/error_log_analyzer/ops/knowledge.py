"""Knowledge Hub governance: outdated and missing runbooks, and an approval step for knowledge updates.

Engineers propose an update (or accepting a guide drafts one); a knowledge manager approves or rejects
it. An approved update is written as a Markdown article to ``knowledge_governance.approved_dir`` and
loaded into the knowledge base at once, so the next guide can cite it.
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from error_log_analyzer.models import CATEGORIES
from error_log_analyzer.store import from_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine

PENDING = "awaiting review"
_VERSION = re.compile(r"\b(?:v|version\s+)(\d+\.\d+(?:\.\d+)?)\b", re.I)


def _is_runbook(a: Any) -> bool:
    return a.id.startswith("RB-") or bool({"runbook", "rollback"} & {t.lower() for t in a.tags})


def governance(engine: "Engine", window_minutes: int = 24 * 60, scope: set[str] | None = None) -> dict[str, Any]:
    """Outdated articles, applications without a runbook, and active errors nothing in the KB matches.
    ``scope`` limits the application lists to a user's clients (articles are shared knowledge)."""
    review_days = engine.settings.knowledge_governance.review_days
    now = engine.now()
    outdated = []
    for a in engine.articles.values():
        reasons = []
        age = None
        if a.updated_at:
            age = (now - a.updated_at).days
            if age > review_days:
                reasons.append(f"not reviewed for {age} days (policy: {review_days})")
        # mentions only versions older than what is deployed now
        current = {app: _deployed(engine, app) for app in a.apps}
        mentioned = _VERSION.findall(a.body)
        for app, ver in current.items():
            if ver and mentioned and all(_vkey(m) < _vkey(ver) for m in mentioned):
                reasons.append(f"mentions {', '.join(sorted(set(mentioned)))} but {app} now runs {ver}")
        if reasons:
            outdated.append({"id": a.id, "title": a.title, "updated_at": a.updated_at.isoformat() if a.updated_at
                             else None, "age_days": age, "reason": "; ".join(reasons), "source": a.source,
                             "runbook": _is_runbook(a)})
    active = engine.list_clusters(window_minutes=window_minutes, scope=scope)
    by_service: dict[str, int] = {}
    for c in active:
        by_service[c["service"]] = by_service.get(c["service"], 0) + 1
    runbooks = [a for a in engine.articles.values() if _is_runbook(a)]
    missing = []
    for service in sorted((set(engine.apps) if scope is None else set(engine.apps) & scope) | set(by_service)):
        app = engine.apps.get(service)
        has = (app and app.runbook and app.runbook in engine.articles) or any(service in a.apps for a in runbooks)
        if not has:
            why = ("CMDB names runbook " + app.runbook + " but it is not in the knowledge base"
                   if app and app.runbook else "no runbook for this application")
            missing.append({"service": service, "reason": why, "active_clusters": by_service.get(service, 0)})
    missing.sort(key=lambda m: -m["active_clusters"])
    return {"review_days": review_days, "outdated": sorted(outdated, key=lambda o: -(o["age_days"] or 0)),
            "missing_runbooks": missing,
            "no_match": [g for g in engine.kb_gaps(window_minutes) if scope is None or g.get("service") in scope]}


def _deployed(engine: "Engine", service: str) -> str | None:
    return engine.store.scalar("SELECT version FROM deployments WHERE service = ? ORDER BY ts DESC LIMIT 1",
                               (service,))


def _vkey(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def drafts(engine: "Engine", status: str | None = None) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM kb_drafts", []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    rows = engine.store.query(sql + " ORDER BY created DESC LIMIT 100", params)
    for r in rows:
        r["created_at"] = from_epoch(r["created"]).isoformat() if r.get("created") else None
        r["reviewed_at"] = from_epoch(r["reviewed"]).isoformat() if r.get("reviewed") else None
        r["apps"] = [a for a in (r.get("apps") or "").split(",") if a]
        r["pending"] = r["status"] == PENDING
    return rows


def propose(engine: "Engine", user: str, *, title: str, body: str, cluster_id: str | None = None,
            category: str | None = None, apps: list[str] | None = None) -> dict[str, Any]:
    if category and category not in CATEGORIES:
        raise ValueError(f"Unknown category {category!r}")
    if cluster_id:
        c = engine.store.one("SELECT service, category FROM clusters WHERE cluster_id = ?", (cluster_id,))
        if not c:
            raise KeyError(cluster_id)
        apps = apps or [c["service"]]
        category = category or c["category"]
    cur = engine.store.execute(
        "INSERT INTO kb_drafts(cluster_id, title, body, status, user, created, category, apps) VALUES (?,?,?,?,?,?,?,?)",
        (cluster_id, title.strip(), body.strip(), PENDING, user, time.time(), category, ",".join(apps or [])))
    return next(d for d in drafts(engine) if d["id"] == cur.lastrowid)


def review(engine: "Engine", draft_id: int, reviewer: str, decision: str, note: str | None = None) -> dict[str, Any]:
    d = engine.store.one("SELECT * FROM kb_drafts WHERE id = ?", (draft_id,))
    if not d:
        raise KeyError(f"draft {draft_id}")
    if d["status"] != PENDING:
        raise ValueError(f"Draft {draft_id} was already {d['status']}")
    if d["user"] == reviewer:
        raise ValueError("A knowledge update needs a second person: you cannot approve your own draft")
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject")
    kb_id = None
    if decision == "approve":
        kb_id = f"KB-U{draft_id:04d}"
        _write_article(engine, kb_id, d, reviewer)
        engine.reload_knowledge()
    engine.store.execute("UPDATE kb_drafts SET status = ?, reviewer = ?, reviewed = ?, review_note = ?, kb_id = ? "
                         "WHERE id = ?", ("approved" if decision == "approve" else "rejected", reviewer, time.time(),
                                          note, kb_id, draft_id))
    return next(x for x in drafts(engine) if x["id"] == draft_id)


def _write_article(engine: "Engine", kb_id: str, d: dict[str, Any], reviewer: str) -> None:
    import yaml

    folder = engine.settings.path(engine.settings.knowledge_governance.approved_dir)
    folder.mkdir(parents=True, exist_ok=True)
    signatures = []
    if d.get("cluster_id"):
        c = engine.store.one("SELECT template FROM clusters WHERE cluster_id = ?", (d["cluster_id"],))
        if c:
            words = [w for w in re.split(r"<\*>|<NUM>|<[A-Z_]+>", c["template"]) if len(w.strip()) > 12]
            signatures = [max(words, key=len).strip()] if words else []
    meta = {"id": kb_id, "title": d["title"], "category": d.get("category") or "", "apps":
            [a for a in (d.get("apps") or "").split(",") if a], "signatures": signatures,
            "tags": ["approved-update"], "updated": engine.now().date().isoformat(),
            "proposed_by": d["user"], "approved_by": reviewer}
    body = d["body"] if "## " in d["body"] else f"## Resolution steps\n{d['body']}"
    text = "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n" + body.strip() + "\n"
    (folder / f"{kb_id}.md").write_text(text, encoding="utf-8")
