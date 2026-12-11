"""Integration routes: catalog, test, add/remove connectors at runtime, ticket and Teams hand-off."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI


def register_integration_routes(app: FastAPI, *, eng: Callable[..., Any], audit: Callable[..., None],
                                not_found: Callable[[KeyError], Exception]) -> None:
    """Add the routes to ``app``. ``eng(request)`` gives the Engine; ``audit(request, user, action, detail, size)``."""
