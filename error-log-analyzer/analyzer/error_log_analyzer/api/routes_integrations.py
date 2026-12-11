"""Integration routes: catalog, test, add/remove connectors at runtime, AI model settings, and the
ServiceNow / Teams hand-off (create a ticket or post a message; nothing is ever remediated)."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from error_log_analyzer.api.auth import User, require
from error_log_analyzer.ops import handoff as handoff_ops
from error_log_analyzer.ops import integrations as integ
from error_log_analyzer.ops import llm_settings


class IntegrationTestBody(BaseModel):
    kind: str = Field(max_length=20)
    type: str = Field(max_length=40)
    config: dict[str, Any] = Field(default_factory=dict)
    name: str | None = Field(default=None, max_length=64)  # an existing integration: "********" keeps its secrets


class IntegrationBody(BaseModel):
    kind: str = Field(max_length=20)
    type: str = Field(max_length=40)
    name: str = Field(default="", max_length=64)  # ignored for hand-off targets (servicenow / teams)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class HandoffPreviewBody(BaseModel):
    target: str = Field(pattern="^(servicenow|teams)$")


class HandoffBody(BaseModel):
    target: str = Field(pattern="^(servicenow|teams)$")
    force: bool = False


class LLMBody(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)       # the primary model (partial: merged over current)
    fallbacks: list[dict[str, Any]] | None = None               # PUT: the whole fallback chain; None keeps it
    tier: int | None = Field(default=None, ge=0, le=20)         # test: fallback tier N (from 1); 0/None primary


def register_integration_routes(app: FastAPI, *, eng: Callable[..., Any], audit: Callable[..., None],
                                not_found: Callable[[KeyError], Exception]) -> None:
    """Add the routes to ``app``. ``eng(request)`` gives the Engine; ``audit(request, user, action, detail, size)``."""

    def fail(exc: Exception) -> HTTPException:
        return HTTPException(getattr(exc, "status", 400), str(exc))

    def check_cluster(request: Request, user: User, cluster_id: str) -> None:
        e = eng(request)
        row = e.store.one("SELECT service FROM clusters WHERE cluster_id = ?", (cluster_id,))
        if not row:
            raise not_found(KeyError(cluster_id))
        scope = getattr(e, "scope_services", None)
        if not user.all_tenants and scope is not None:
            allowed = scope(user.tenants)
            if allowed is not None and row["service"] not in allowed:
                raise not_found(KeyError(cluster_id))

    # -- integrations (admin) ---------------------------------------------------------

    @app.get("/integrations/catalog")
    def integrations_catalog(user: User = Depends(require("admin"))) -> list[dict[str, Any]]:
        return integ.catalog()

    @app.get("/integrations")
    def integrations_list(request: Request, user: User = Depends(require("admin"))) -> list[dict[str, Any]]:
        try:
            return integ.list_integrations(eng(request))
        except integ.IntegrationError as exc:
            raise fail(exc) from exc

    @app.post("/integrations/test")
    def integrations_test(body: IntegrationTestBody, request: Request,
                          user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            status = integ.test_integration(eng(request), body.kind, body.type, body.config, body.name)
        except integ.IntegrationError as exc:
            raise fail(exc) from exc
        audit(request, user, "integration_test", {"kind": body.kind, "type": body.type, "name": body.name,
                                                  "ok": status.ok})
        return status.model_dump()

    @app.post("/integrations")
    def integrations_save(body: IntegrationBody, request: Request,
                          user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            out = integ.save_integration(eng(request), kind=body.kind, type_=body.type, name=body.name,
                                         config=body.config, enabled=body.enabled)
        except (integ.IntegrationError, handoff_ops.HandoffError) as exc:
            raise fail(exc) from exc
        item = out["integration"]
        audit(request, user, "integration_save", {
            "kind": item["kind"], "type": item["type"], "name": item["name"], "enabled": item["enabled"],
            "created": out["created"], "secret_env": [s["env"] for s in out["secrets_to_persist"]]})
        return out

    @app.delete("/integrations/{name}")
    def integrations_delete(name: str, request: Request, kind: str | None = None,
                            user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            out = integ.delete_integration(eng(request), name, kind)
        except integ.IntegrationError as exc:
            raise fail(exc) from exc
        audit(request, user, "integration_delete", out["removed"])
        return out

    # -- AI model settings (admin) ---------------------------------------------------------

    @app.get("/settings/llm")
    def llm_get(request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        return llm_settings.view(eng(request))

    @app.get("/settings/llm/ollama-models")
    def llm_ollama_models(request: Request, api_base: str | None = None,
                          user: User = Depends(require("admin"))) -> dict[str, Any]:
        return llm_settings.ollama_models(eng(request), api_base)

    @app.post("/settings/llm/test")
    def llm_test(body: LLMBody, request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            out = llm_settings.test(eng(request), body.config, body.tier)
        except integ.IntegrationError as exc:
            raise fail(exc) from exc
        audit(request, user, "llm_test", {"provider": body.config.get("provider"), "model": body.config.get("model"),
                                          "tier": body.tier or 0, "ok": out.get("ok")})
        return out

    @app.post("/settings/llm/gateway-check")
    def llm_gateway_check(request: Request, fix: bool = False, model: str | None = None,
                          user: User = Depends(require("admin"))) -> dict[str, Any]:
        from error_log_analyzer.ops.gateway_check import gateway_check

        out = gateway_check(model=model, fix=fix, engine=eng(request) if fix else None)
        audit(request, user, "llm_gateway_check", {"ok": out["ok"], "model": out["model"], "fix": fix})
        return out

    @app.put("/settings/llm")
    def llm_put(body: LLMBody, request: Request, user: User = Depends(require("admin"))) -> dict[str, Any]:
        try:
            out = llm_settings.save(eng(request), body.config, body.fallbacks)
        except integ.IntegrationError as exc:
            raise fail(exc) from exc
        cur = out["current"]
        audit(request, user, "llm_settings", {
            "provider": cur.get("provider"), "model": cur.get("model"), "api_base": cur.get("api_base"),
            "effort": cur.get("effort"),
            "fallbacks": [f"{t.get('provider')}:{t.get('model')}" for t in out["fallbacks"]],
            "key_env": [s["env"] for s in out["secrets_to_persist"]]})
        return out

    # -- hand-off (ticket / Teams message; never remediation) --------------------------------

    @app.get("/handoff/targets")
    def handoff_targets(request: Request, user: User = Depends(require("view"))) -> list[dict[str, Any]]:
        return handoff_ops.targets(eng(request).settings)

    @app.post("/clusters/{cluster_id}/handoff/preview")
    def handoff_preview(cluster_id: str, body: HandoffPreviewBody, request: Request,
                        user: User = Depends(require("handoff"))) -> dict[str, Any]:
        check_cluster(request, user, cluster_id)
        try:
            return handoff_ops.preview(eng(request), cluster_id, body.target)
        except KeyError as exc:
            raise not_found(exc) from exc
        except handoff_ops.HandoffError as exc:
            raise fail(exc) from exc

    @app.post("/clusters/{cluster_id}/handoff")
    def handoff_send(cluster_id: str, body: HandoffBody, request: Request,
                     user: User = Depends(require("handoff"))) -> dict[str, Any]:
        check_cluster(request, user, cluster_id)
        try:
            out = handoff_ops.send(eng(request), cluster_id, body.target, user.username, force=body.force)
        except KeyError as exc:
            raise not_found(exc) from exc
        except handoff_ops.HandoffError as exc:
            audit(request, user, "handoff_failed", {"cluster_id": cluster_id, "target": body.target,
                                                    "error": str(exc)[:300]})
            raise fail(exc) from exc
        audit(request, user, f"handoff_{body.target}", {
            "cluster_id": cluster_id, "target": body.target, "result": out["result"], "ref": out.get("number"),
            "handoff_id": out.get("handoff_id"), "force": body.force})
        return out

    @app.get("/clusters/{cluster_id}/handoffs")
    def handoff_history(cluster_id: str, request: Request, refresh: bool = False,
                        user: User = Depends(require("view"))) -> list[dict[str, Any]]:
        check_cluster(request, user, cluster_id)
        out = handoff_ops.history(eng(request), cluster_id, refresh=refresh)
        if refresh:
            audit(request, user, "handoff_refresh", {"cluster_id": cluster_id}, len(out))
        return out
