"""Connector registry: builds sources from config entries by their ``type``."""

from __future__ import annotations

import importlib
from typing import Any, Callable

from logsage.connectors.base import LogSource

SOURCE_TYPES: dict[str, type[LogSource]] = {}

# type name -> module that registers it (imported lazily so optional dependencies stay optional)
_BUILTIN_MODULES = {
    "file": "logsage.connectors.file",
    "splunk": "logsage.connectors.splunk",
    "elasticsearch": "logsage.connectors.elasticsearch",
    "opensearch": "logsage.connectors.elasticsearch",
    "loki": "logsage.connectors.loki",
    "servicenow": "logsage.connectors.servicenow",
    "http": "logsage.connectors.generic_http",
    "mcp": "logsage.connectors.mcp_source",
}


def register(type_name: str) -> Callable[[type[LogSource]], type[LogSource]]:
    def deco(cls: type[LogSource]) -> type[LogSource]:
        cls.type = type_name
        SOURCE_TYPES[type_name] = cls
        return cls
    return deco


def build_source(entry: dict[str, Any]) -> LogSource:
    type_name = entry.get("type", "")
    if type_name not in SOURCE_TYPES and type_name in _BUILTIN_MODULES:
        importlib.import_module(_BUILTIN_MODULES[type_name])
    if type_name not in SOURCE_TYPES:
        raise ValueError(f"Unknown source type {type_name!r}. Known: {sorted(_BUILTIN_MODULES)}")
    name = entry.get("name") or type_name
    return SOURCE_TYPES[type_name](name, entry)


def build_sources(entries: list[dict[str, Any]], include_disabled: bool = False) -> list[LogSource]:
    out = []
    for entry in entries:
        if not include_disabled and not entry.get("enabled", True):
            continue
        out.append(build_source(entry))
    return out
