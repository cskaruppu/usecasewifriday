"""Builds knowledge / incident / CMDB / change providers from config entries."""

from __future__ import annotations

from typing import Any

from error_log_analyzer.knowledge.base import Provider


def build_provider(entry: dict[str, Any]) -> Provider:
    type_name = entry.get("type", "local")
    name = entry.get("name") or type_name
    if type_name == "local":
        from error_log_analyzer.knowledge.local import LocalProvider
        return LocalProvider(name, entry)
    if type_name == "servicenow":
        from error_log_analyzer.connectors.servicenow import ServiceNowProvider
        return ServiceNowProvider(name, entry)
    raise ValueError(f"Unknown knowledge provider type {type_name!r}")


def build_providers(entries: list[dict[str, Any]]) -> list[Provider]:
    return [build_provider(e) for e in entries if e.get("enabled", True)]
