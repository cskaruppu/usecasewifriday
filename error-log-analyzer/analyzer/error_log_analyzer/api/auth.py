"""Login, JWT tokens and role-based permissions.

Users live in ``config/users.yaml`` with bcrypt hashes (``python -m error_log_analyzer hash-password``).
Every request is checked against the permission map below, and every data access
is written to the audit table.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import bcrypt
import jwt
import yaml
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from error_log_analyzer.config import Settings

ROLES = ("viewer", "engineer", "sre", "knowledge_manager", "admin")

PERMISSIONS: dict[str, set[str]] = {
    # see triage, guides and insights (masked text only)
    "view": {"viewer", "engineer", "sre", "knowledge_manager", "admin"},
    # see surrounding raw (still masked) log lines and evidence
    "view_raw": {"engineer", "sre", "admin"},
    "analyze": {"engineer", "sre", "admin"},          # upload files for analysis, regenerate guides
    "ask": {"engineer", "sre", "admin"},              # natural-language questions over logs
    "query_sources": {"sre", "admin"},                # live queries against Splunk / Elastic / Loki
    "feedback": {"engineer", "sre", "knowledge_manager", "admin"},
    "release_guard": {"engineer", "sre", "admin"},
    "demo_control": {"sre", "admin"},                 # inject demo scenarios
    "kb_manage": {"knowledge_manager", "admin"},      # KB gaps and drafts; no access to raw logs
    "kb_propose": {"engineer", "sre", "knowledge_manager", "admin"},  # propose a knowledge update for review
    "kb_approve": {"knowledge_manager", "admin"},     # approve or reject proposed knowledge updates
    "handoff": {"engineer", "sre", "admin"},          # create a ServiceNow ticket / post to Teams (never remediates)
    "reports": {"viewer", "engineer", "sre", "knowledge_manager", "admin"},  # handover and health reports
    "admin": {"admin"},                               # sources, audit, reset
}

# Personas pick the landing page and what is shown first; permissions still come from the role.
PERSONAS: dict[str, dict[str, str]] = {
    "l1": {"label": "L1 support", "landing": "triage",
           "focus": "Act on high-confidence incidents; hand the rest on with one click."},
    "l2l3": {"label": "L2/L3 engineer", "landing": "workspace",
             "focus": "Investigate: evidence, hypotheses, the service map and the resolution guide."},
    "sme": {"label": "Subject-matter expert", "landing": "sme_queue",
            "focus": "Low-confidence incidents routed to you, and knowledge updates to review."},
    "manager": {"label": "Manager", "landing": "overview",
                "focus": "Error heatmap, SLA risk, shift handover and the health report."},
}
DEFAULT_PERSONA = {"viewer": "l1", "engineer": "l2l3", "sre": "l2l3", "knowledge_manager": "sme", "admin": "manager"}

_bearer = HTTPBearer(auto_error=False)


@dataclass
class User:
    username: str
    role: str
    display_name: str
    tenants: tuple[str, ...] = ("*",)  # clients this user may see; "*" = all
    persona: str = ""

    def __post_init__(self) -> None:
        if self.persona not in PERSONAS:
            self.persona = DEFAULT_PERSONA.get(self.role, "l1")

    @property
    def all_tenants(self) -> bool:
        return "*" in self.tenants or self.role == "admin"

    def sees_tenant(self, tenant: str | None) -> bool:
        return self.all_tenants or (tenant or "") in self.tenants

    def can(self, permission: str) -> bool:
        return self.role in PERMISSIONS.get(permission, set())

    @property
    def permissions(self) -> list[str]:
        return sorted(p for p, roles in PERMISSIONS.items() if self.role in roles)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


class Auth:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.users_path = settings.path(settings.security.users_file)
        self.secret = self._secret()
        self._users: dict[str, dict[str, Any]] = {}
        self._mtime = 0.0
        self._failures: dict[str, list[float]] = {}

    def _secret(self) -> str:
        configured = self.settings.security.jwt_secret
        if configured and configured != "change-me-in-production":
            return configured
        # no secret configured: generate one per installation and keep it in the state folder
        path: Path = self.settings.state_path / "jwt.secret"
        if not path.exists():
            path.write_text(secrets.token_urlsafe(48))
        return path.read_text().strip()

    def users(self) -> dict[str, dict[str, Any]]:
        try:
            mtime = self.users_path.stat().st_mtime
        except FileNotFoundError:
            return {}
        if mtime != self._mtime:
            data = yaml.safe_load(self.users_path.read_text(encoding="utf-8")) or {}
            self._users = {u["username"]: u for u in data.get("users", []) if u.get("role") in ROLES}
            self._mtime = mtime
        return self._users

    def login(self, username: str, password: str) -> tuple[str, User]:
        now = time.time()
        recent = [t for t in self._failures.get(username, []) if now - t < 300]
        if len(recent) >= 5:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many failed attempts; wait five minutes")
        u = self.users().get(username)
        ok = bool(u) and bcrypt.checkpw(password.encode(), str(u.get("password_hash", "")).encode())
        if not ok:
            self._failures[username] = recent + [now]
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
        self._failures.pop(username, None)
        user = _user(username, u)
        token = jwt.encode({"sub": username, "role": user.role, "name": user.display_name,
                            "exp": int(now + self.settings.security.token_minutes * 60), "iat": int(now)},
                           self.secret, algorithm="HS256")
        return token, user

    def verify(self, token: str) -> User:
        try:
            claims = jwt.decode(token, self.secret, algorithms=["HS256"])
        except jwt.PyJWTError as exc:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from exc
        u = self.users().get(claims["sub"])
        if not u:  # user removed since the token was issued
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown user")
        return _user(claims["sub"], u)


def _user(username: str, u: dict[str, Any]) -> User:
    tenants = u.get("tenants") or ["*"]
    if isinstance(tenants, str):
        tenants = [tenants]
    return User(username, u["role"], u.get("display_name", username), tuple(str(t) for t in tenants),
                str(u.get("persona") or ""))


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> User:
    auth: Auth = request.app.state.auth
    if creds is None:
        if auth.settings.security.allow_anonymous_viewer:
            return User("anonymous", "viewer", "Anonymous viewer")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
    return auth.verify(creds.credentials)


def require(permission: str):
    def dep(user: User = Depends(current_user)) -> User:
        if not user.can(permission):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Your role ({user.role}) cannot {permission.replace('_', ' ')}")
        return user
    return dep
