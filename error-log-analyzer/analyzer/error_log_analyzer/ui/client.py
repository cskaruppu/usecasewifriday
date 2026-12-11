"""Thin API client for the UI. The token lives in the Streamlit session only."""

from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st

API = os.environ.get("ELA_API", "http://127.0.0.1:8100").rstrip("/")


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@st.cache_resource
def _http() -> httpx.Client:
    return httpx.Client(base_url=API, timeout=httpx.Timeout(240, connect=5))


def call(method: str, path: str, raw: bool = False, **kwargs: Any) -> Any:
    headers = {}
    if st.session_state.get("token"):
        headers["Authorization"] = f"Bearer {st.session_state['token']}"
    try:
        r = _http().request(method, path, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        raise ApiError(0, f"The API at {API} is not reachable ({type(exc).__name__}). Is it running?") from exc
    if r.status_code == 401 and "token" in st.session_state:
        st.session_state.pop("token", None)
        st.session_state.pop("user", None)
        raise ApiError(401, "Your session expired. Sign in again.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ApiError(r.status_code, str(detail))
    if raw:
        return r.text
    return r.json()


def get(path: str, **params: Any) -> Any:
    return call("GET", path, params={k: v for k, v in params.items() if v is not None})


def post(path: str, body: dict[str, Any] | None = None, **params: Any) -> Any:
    return call("POST", path, json=body or {}, params={k: v for k, v in params.items() if v is not None})


def get_text(path: str, **params: Any) -> str:
    """A text/plain or text/markdown endpoint (Cypher export, report downloads)."""
    return call("GET", path, raw=True, params={k: v for k, v in params.items() if v is not None})


# Status codes that mean "this endpoint is not available on this API build yet" rather than a failure.
NOT_LIVE = (404, 405, 501)


def optional(path: str, default: Any = None, **params: Any) -> Any:
    """GET an endpoint that may not exist on older API builds: returns ``default`` (no error box) when it is
    missing or the role may not use it; other errors are shown as usual."""
    try:
        return get(path, **params)
    except ApiError as exc:
        if exc.status in NOT_LIVE or exc.status == 403:
            return default
        st.error(exc.detail, icon=":material/error:")
        return default


def safe(fn, *args, default=None, **kwargs):
    """Call the API and show a readable error instead of a stack trace."""
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        if exc.status == 403:
            st.info(exc.detail, icon=":material/lock:")
        else:
            st.error(exc.detail, icon=":material/error:")
        return default


def can(permission: str) -> bool:
    user = st.session_state.get("user") or {}
    return permission in user.get("permissions", [])


def in_tenant(row: dict[str, Any]) -> bool:
    """Whether a row's client is inside the signed-in user's tenant scope. The API enforces tenant scope; this
    only keeps the UI consistent if a row slips through. Rows without a client field are kept."""
    tenants = st.session_state.get("tenants") or ["*"]
    return "*" in tenants or not row.get("client") or row.get("client") in tenants
