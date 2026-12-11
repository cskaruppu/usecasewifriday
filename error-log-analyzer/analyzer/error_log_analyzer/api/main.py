"""REST API for the TCS AI-Driven Application Error Log Analyzer.

Run with ``python -m error_log_analyzer api``. Every endpoint needs a bearer token from
``POST /auth/login`` and is checked against the caller's role; data access is audited.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from error_log_analyzer import PRODUCT_NAME, __version__
from error_log_analyzer.agent.ask import AskAgent
from error_log_analyzer.api.auth import PERSONAS, ROLES, Auth, User, current_user, require
from error_log_analyzer.api.routes_integrations import register_integration_routes
from error_log_analyzer.api.routes_ops import register_ops_routes
from error_log_analyzer.config import Settings, load_settings
from error_log_analyzer.engine import Engine
from error_log_analyzer.incident_graph import to_cypher
from error_log_analyzer.models import CATEGORIES

log = logging.getLogger("error_log_analyzer.api")

MAX_UPLOAD_CHARS = 25_000_000


class LoginBody(BaseModel):
    username: str
    password: str


class FeedbackBody(BaseModel):
    action: str = Field(pattern="^(accept|reject|correct)$")
    category: str | None = None
    note: str | None = Field(default=None, max_length=2000)


class UploadBody(BaseModel):
    filename: str = Field(default="upload.log", max_length=200)
    text: str
    service: str | None = None


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    live: bool = False
    history: list[dict[str, str]] = Field(default_factory=list)


class InjectBody(BaseModel):
    scenario: str = Field(max_length=80)
    duration_minutes: float | None = Field(default=None, gt=0, le=240)


def create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = Engine(settings)
        app.state.engine = engine
        app.state.auth = Auth(settings)
        app.state.ask = AskAgent(engine)
        if start_background:
            engine.start()
        yield
        engine.stop()
        engine.store.close()

    app = FastAPI(title=PRODUCT_NAME, version=__version__, lifespan=lifespan,
                  description="Read-only error-log triage: clustering, classification, cited resolution guides.")
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"],
                       allow_methods=["*"], allow_headers=["*"])

    def eng(request: Request) -> Engine:
        return request.app.state.engine

    def audit(request: Request, user: User, action: str, detail: dict[str, Any] | None = None,
              size: int | None = None) -> None:
        request.app.state.engine.store.audit(user.username, user.role, action, detail, size)

    def not_found(exc: KeyError) -> HTTPException:
        return HTTPException(404, f"Not found: {exc.args[0] if exc.args else ''}")

    # -- public --------------------------------------------------------------

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        e = eng(request)
        return {"ok": True, "product": PRODUCT_NAME, "version": __version__, "llm": e.llm.label,
                "sources": len(e.sources), "clock": e.settings.engine.clock, "demo": e.settings.demo.enabled}

    @app.post("/auth/login")
    def login(body: LoginBody, request: Request) -> dict[str, Any]:
        auth: Auth = request.app.state.auth
        try:
            token, user = auth.login(body.username, body.password)
        except HTTPException:
            eng(request).store.audit(body.username, "-", "login_failed", {})
            raise
        audit(request, user, "login")
        return {"token": token, "user": {"username": user.username, "role": user.role, "name": user.display_name,
                                         "permissions": user.permissions}}

    @app.get("/me")
    def me(user: User = Depends(current_user)) -> dict[str, Any]:
        return {"username": user.username, "role": user.role, "name": user.display_name,
                "permissions": user.permissions, "tenants": list(user.tenants), "persona": user.persona,
                "persona_info": PERSONAS[user.persona], "personas": PERSONAS}

    @app.get("/meta")
    def meta(request: Request, user: User = Depends(require("view"))) -> dict[str, Any]:
        e = eng(request)
        services = sorted(set(e.apps) | {r["service"] for r in e.store.query("SELECT DISTINCT service FROM clusters")})
        return {"product": PRODUCT_NAME, "client": e.settings.client, "categories": CATEGORIES, "roles": ROLES,
                "services": services, "llm": e.llm.label, "demo": e.settings.demo.enabled,
                "clock": e.settings.engine.clock, "now": e.now().isoformat(),
                "sources": [{"name": s.name, "type": s.type} for s in e.sources.values()],
                "apps": {k: v.model_dump() for k, v in e.apps.items()}}

    # -- triage ----------------------------------------------------------------

    @app.get("/overview")
    def overview(request: Request, service: str | None = None, window: int = 60,
                 user: User = Depends(require("view"))) -> dict[str, Any]:
        return eng(request).overview(service, window)

    @app.get("/timeline")
    def timeline(request: Request, service: str | None = None, window: int = 60,
                 user: User = Depends(require("view"))) -> dict[str, Any]:
        return eng(request).timeline(service, window)

    @app.get("/clusters")
    def clusters(request: Request, service: str | None = None, window: int = 60, only_new: bool = False,
                 user: User = Depends(require("view"))) -> list[dict[str, Any]]:
        return eng(request).list_clusters(service, window, only_new)

    @app.get("/clusters/{cluster_id}")
    def cluster(cluster_id: str, request: Request, user: User = Depends(require("view"))) -> dict[str, Any]:
        try:
            d = eng(request).cluster_detail(cluster_id, ensure_guide=user.can("analyze"))
        except KeyError as exc:
            raise not_found(exc) from exc
        if not user.can("view_raw"):
            # viewers and knowledge managers see the guide but not the surrounding log lines
            d["lines"] = [ln for ln in d["lines"] if ln["own"]][:3]
            for h in d["correlation"]["hops"]:
                h.pop("evidence", None)
        audit(request, user, "view_cluster", {"cluster_id": cluster_id}, len(d["lines"]))
        return d

    @app.get("/clusters/{cluster_id}/graph.cypher", response_class=PlainTextResponse)
    def cluster_cypher(cluster_id: str, request: Request, user: User = Depends(require("view"))) -> str:
        """The incident graph as Cypher, to load into Neo4j."""
        try:
            d = eng(request).cluster_detail(cluster_id, ensure_guide=False)
        except KeyError as exc:
            raise not_found(exc) from exc
        audit(request, user, "export_graph", {"cluster_id": cluster_id}, len(d["graph"]["nodes"]))
        return to_cypher(d["graph"])

    @app.post("/clusters/{cluster_id}/guide")
    def regenerate(cluster_id: str, request: Request, user: User = Depends(require("analyze"))) -> dict[str, Any]:
        try:
            g = eng(request).generate_guide(cluster_id)
        except KeyError as exc:
            raise not_found(exc) from exc
        audit(request, user, "regenerate_guide", {"cluster_id": cluster_id})
        return g.model_dump(mode="json")

    @app.post("/clusters/{cluster_id}/feedback")
    def feedback(cluster_id: str, body: FeedbackBody, request: Request,
                 user: User = Depends(require("feedback"))) -> dict[str, Any]:
        try:
            out = eng(request).feedback(cluster_id, user.username, body.action, body.category, body.note)
        except KeyError as exc:
            raise not_found(exc) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        audit(request, user, f"feedback_{body.action}", {"cluster_id": cluster_id, "category": body.category})
        return out

    @app.get("/release-guard")
    def release_guard(request: Request, window: int = 180,
                      user: User = Depends(require("release_guard"))) -> list[dict[str, Any]]:
        return eng(request).release_guard(window)

    # -- upload and ask ------------------------------------------------------------

    @app.post("/analyze/upload")
    def upload(body: UploadBody, request: Request, user: User = Depends(require("analyze"))) -> dict[str, Any]:
        if len(body.text) > MAX_UPLOAD_CHARS:
            raise HTTPException(413, "File too large for an interactive upload (25 MB); point a file source at it instead")
        out = eng(request).analyze_text(body.text, body.filename, body.service)
        audit(request, user, "upload", {"filename": body.filename, "lines": out["lines"]}, out["events"])
        return out

    @app.post("/ask")
    def ask(body: AskBody, request: Request, user: User = Depends(require("ask"))) -> dict[str, Any]:
        allow_live = body.live and user.can("query_sources")
        out = request.app.state.ask.ask(body.question, allow_live=allow_live, history=body.history)
        audit(request, user, "ask", {"question": body.question[:300], "live": allow_live,
                                     "tools": [c["tool"] for c in out["tool_calls"]]})
        if body.live and not allow_live:
            out["note"] = "Live platform queries need the SRE or admin role; answered from ingested events."
        return out

    # -- knowledge ---------------------------------------------------------------------

    @app.get("/kb/search")
    def kb_search(q: str, request: Request, user: User = Depends(require("view"))) -> list[dict[str, Any]]:
        return eng(request).kb_search(q)

    @app.get("/kb/gaps")
    def kb_gaps(request: Request, user: User = Depends(require("kb_manage"))) -> list[dict[str, Any]]:
        return eng(request).kb_gaps()

    @app.get("/kb/drafts")
    def kb_drafts(request: Request, user: User = Depends(require("kb_manage"))) -> list[dict[str, Any]]:
        return eng(request).kb_drafts()

    @app.post("/kb/reload")
    def kb_reload(request: Request, user: User = Depends(require("kb_manage"))) -> dict[str, Any]:
        e = eng(request)
        e.reload_knowledge()
        audit(request, user, "kb_reload")
        return {"articles": len(e.articles), "incidents": len(e.incidents), "apps": len(e.apps)}

    @app.get("/insights")
    def insights(request: Request, user: User = Depends(require("view"))) -> dict[str, Any]:
        return eng(request).insights()

    # -- sources and admin ---------------------------------------------------------------

    @app.get("/sources")
    def sources(request: Request, user: User = Depends(require("view"))) -> list[dict[str, Any]]:
        out = eng(request).sources_status()
        if not user.can("admin"):
            for s in out:
                s.pop("config", None)
        return out

    @app.post("/sources/{name}/test")
    def test_source(name: str, request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            res = eng(request).test_source(name)
        except KeyError as exc:
            raise not_found(exc) from exc
        audit(request, user, "test_source", {"source": name, "ok": res.get("ok")})
        return res

    @app.post("/sources/poll")
    def poll_now(request: Request, user: User = Depends(require("analyze"))) -> dict[str, Any]:
        return {"read": eng(request).poll_once()}

    @app.get("/audit")
    def audit_log(request: Request, limit: int = 200, user: User = Depends(require("admin"))) -> list[dict[str, Any]]:
        return eng(request).store.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(limit, 2000),))

    @app.post("/admin/reset")
    def reset(request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        e = eng(request)
        e.reset()
        if e.settings.demo.enabled:
            try:
                e.demo_call("POST", "/reset")
            except Exception as exc:  # noqa: BLE001
                log.info("Generator reset failed: %s", exc)
        audit(request, user, "reset")
        return {"ok": True}

    # -- demo control (generator) -------------------------------------------------------

    def demo(request: Request, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return eng(request).demo_call(method, path, body)
        except RuntimeError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Demo generator not reachable: {exc}") from exc

    @app.get("/demo/status")
    def demo_status(request: Request, user: User = Depends(require("view"))) -> dict[str, Any]:
        return demo(request, "GET", "/status")

    @app.get("/demo/scenarios")
    def demo_scenarios(request: Request, user: User = Depends(require("view"))) -> Any:
        return demo(request, "GET", "/scenarios")

    @app.post("/demo/inject")
    def demo_inject(body: InjectBody, request: Request, user: User = Depends(require("demo_control"))) -> dict[str, Any]:
        out = demo(request, "POST", "/inject", body.model_dump(exclude_none=True))
        audit(request, user, "demo_inject", {"scenario": body.scenario})
        return out

    # feature routes live in their own modules
    register_ops_routes(app, eng=eng, audit=audit, not_found=not_found)
    register_integration_routes(app, eng=eng, audit=audit, not_found=not_found)

    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn error_log_analyzer.api.main:app_factory --factory``."""
    return create_app()
