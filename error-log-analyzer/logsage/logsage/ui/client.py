"""Thin API client for the UI. The token lives in the Streamlit session only."""

from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st

API = os.environ.get("LOGSAGE_API", "http://127.0.0.1:8100").rstrip("/")


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@st.cache_resource
def _http() -> httpx.Client:
    return httpx.Client(base_url=API, timeout=httpx.Timeout(240, connect=5))


def call(method: str, path: str, **kwargs: Any) -> Any:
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
    return r.json()


def get(path: str, **params: Any) -> Any:
    return call("GET", path, params={k: v for k, v in params.items() if v is not None})


def post(path: str, body: dict[str, Any] | None = None, **params: Any) -> Any:
    return call("POST", path, json=body or {}, params={k: v for k, v in params.items() if v is not None})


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
