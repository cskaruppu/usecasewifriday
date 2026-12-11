"""Operations routes: overview heatmap, queues, SLA risk, reports, knowledge governance, admin governance.

Every route that returns client data is limited to the services of the user's tenants
(``Engine.scope_services``). Admins and users with tenants ``["*"]`` see everything.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from error_log_analyzer.api.auth import User, current_user, require
from error_log_analyzer.ops import governance as gov
from error_log_analyzer.ops import knowledge, overview, reports


class DraftBody(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    body: str = Field(..., min_length=10, max_length=50_000)
    cluster_id: str | None = Field(None, max_length=64)
    category: str | None = Field(None, max_length=64)
    apps: list[str] | None = None


class ReviewBody(BaseModel):
    decision: str = Field(..., pattern="^(approve|reject)$")
    note: str | None = Field(None, max_length=2000)


def any_of(*permissions: str) -> Callable[..., User]:
    def dep(user: User = Depends(current_user)) -> User:
        if not any(user.can(p) for p in permissions):
            raise HTTPException(403, f"Your role ({user.role}) cannot do this; needs one of: {', '.join(permissions)}")
        return user
    return dep


class _Cache:
    """Short-lived cache for reports, so a narrated report is not re-written on every page load."""

    def __init__(self, ttl: float = 300):
        self.ttl = ttl
        self._data: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: Any, make: Callable[[], Any], fresh: bool = False) -> Any:
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and not fresh and now - hit[0] < self.ttl:
                return hit[1]
        value = make()
        with self._lock:
            self._data[key] = (now, value)
            if len(self._data) > 64:
                for k in sorted(self._data, key=lambda k: self._data[k][0])[:16]:
                    self._data.pop(k, None)
        return value


def scope_of(request: Request, user: User) -> set[str] | None:
    return None if user.all_tenants else request.app.state.engine.scope_services(user.tenants)


def check_cluster(request: Request, user: User, cluster_id: str) -> None:
    """404 for a cluster outside the user's clients (the same answer as one that does not exist)."""
    scope = scope_of(request, user)
    if scope is None:
        return
    row = request.app.state.engine.store.one("SELECT service FROM clusters WHERE cluster_id = ?", (cluster_id,))
    if row and row["service"] not in scope:
        raise HTTPException(404, f"Not found: {cluster_id}")


def register_ops_routes(app: FastAPI, *, eng: Callable[..., Any], audit: Callable[..., None],
                        not_found: Callable[[KeyError], Exception]) -> None:
    """Add the routes to ``app``. ``eng(request)`` gives the Engine; ``audit(request, user, action, detail, size)``."""
    cache = _Cache()

    def _key(user: User, request: Request, *parts: Any) -> tuple:
        scope = scope_of(request, user)
        return (*parts, None if scope is None else tuple(sorted(scope)))

    # -- overview and queues ----------------------------------------------------

    @app.get("/ops/overview")
    def ops_overview(request: Request, window: int = 60, buckets: int = 12, dim: str = "client",
                     user: User = Depends(require("view"))) -> dict[str, Any]:
        if dim not in overview.DIMS:
            raise HTTPException(400, f"dim must be one of {', '.join(overview.DIMS)}")
        window = max(5, min(window, 30 * 24 * 60))
        buckets = max(4, min(buckets, 48))
        return overview.overview(eng(request), dim=dim, window_minutes=window, buckets=buckets,
                                 scope=scope_of(request, user))

    @app.get("/ops/queues")
    def ops_queues(request: Request, window: int = 1440, user: User = Depends(require("view"))) -> dict[str, Any]:
        return overview.queues(eng(request), window_minutes=max(5, min(window, 30 * 24 * 60)),
                               scope=scope_of(request, user))

    # -- reports ------------------------------------------------------------------

    def _handover(request: Request, user: User, hours: float, narrate: bool, fresh: bool) -> dict[str, Any]:
        hours = max(1.0, min(hours, 72.0))
        return cache.get(_key(user, request, "handover", hours, narrate),
                         lambda: reports.handover(eng(request), hours, scope_of(request, user), narrate=narrate), fresh)

    def _health(request: Request, user: User, period: str, narrate: bool, fresh: bool) -> dict[str, Any]:
        if period not in ("day", "week"):
            raise HTTPException(400, "period must be day or week")
        return cache.get(_key(user, request, "health", period, narrate),
                         lambda: reports.health(eng(request), period, scope_of(request, user), narrate=narrate), fresh)

    @app.get("/reports/handover")
    def report_handover(request: Request, hours: float = 8, narrate: bool = True, fresh: bool = False,
                        user: User = Depends(require("reports"))) -> dict[str, Any]:
        out = _handover(request, user, hours, narrate, fresh)
        audit(request, user, "report_handover", {"hours": hours}, len(out.get("open", [])))
        return out

    @app.get("/reports/handover.md", response_class=PlainTextResponse)
    def report_handover_md(request: Request, hours: float = 8, narrate: bool = True,
                           user: User = Depends(require("reports"))) -> str:
        return _handover(request, user, hours, narrate, False)["markdown"]

    @app.get("/reports/health")
    def report_health(request: Request, period: str = "day", narrate: bool = True, fresh: bool = False,
                      user: User = Depends(require("reports"))) -> dict[str, Any]:
        out = _health(request, user, period, narrate, fresh)
        audit(request, user, "report_health", {"period": period})
        return out

    @app.get("/reports/health.md", response_class=PlainTextResponse)
    def report_health_md(request: Request, period: str = "day", narrate: bool = True,
                         user: User = Depends(require("reports"))) -> str:
        return _health(request, user, period, narrate, False)["markdown"]

    # -- knowledge governance --------------------------------------------------------

    @app.get("/kb/governance")
    def kb_governance(request: Request, window: int = 1440,
                      user: User = Depends(require("view"))) -> dict[str, Any]:
        return knowledge.governance(eng(request), max(60, min(window, 30 * 24 * 60)), scope_of(request, user))

    @app.post("/kb/drafts")
    def kb_propose(body: DraftBody, request: Request, user: User = Depends(require("kb_propose"))) -> dict[str, Any]:
        if body.cluster_id:
            check_cluster(request, user, body.cluster_id)
        try:
            d = knowledge.propose(eng(request), user.username, title=body.title, body=body.body,
                                  cluster_id=body.cluster_id, category=body.category, apps=body.apps)
        except KeyError as exc:
            raise not_found(exc) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        audit(request, user, "kb_propose", {"draft_id": d["id"], "cluster_id": body.cluster_id})
        return d

    @app.post("/kb/drafts/{draft_id}/review")
    def kb_review(draft_id: int, body: ReviewBody, request: Request,
                  user: User = Depends(require("kb_approve"))) -> dict[str, Any]:
        try:
            d = knowledge.review(eng(request), draft_id, user.username, body.decision, body.note)
        except KeyError as exc:
            raise not_found(exc) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        audit(request, user, f"kb_{body.decision}", {"draft_id": draft_id, "kb_id": d.get("kb_id")})
        return d

    # -- admin governance ----------------------------------------------------------------

    @app.get("/admin/governance")
    def admin_governance(request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        out = gov.governance(eng(request), request.app.state.auth)
        audit(request, user, "view_governance", None, len(out["llm_calls"]))
        return out
