"""Interfaces for knowledge, incident, CMDB and change providers (all read-only)."""

from __future__ import annotations

from abc import ABC
from datetime import datetime
from typing import Any, ClassVar

from error_log_analyzer.models import AppMeta, ConnectionStatus, Deployment, Incident, KBArticle


class Provider(ABC):
    """A read-only provider. Override the methods for the kinds of data it serves."""

    type: ClassVar[str] = "base"
    serves: ClassVar[set[str]] = set()  # subset of {"kb", "incidents", "cmdb", "changes"}

    def __init__(self, name: str, config: dict[str, Any]):
        self.name = name
        self.config = config
        self.enabled = bool(config.get("enabled", True))
        self.last_error: str | None = None

    def test_connection(self) -> ConnectionStatus:
        return ConnectionStatus(ok=True, detail="local")

    def articles(self) -> list[KBArticle]:
        return []

    def incidents(self) -> list[Incident]:
        return []

    def apps(self) -> list[AppMeta]:
        return []

    def deployments(self, since: datetime | None = None) -> list[Deployment]:
        return []
