"""Local file providers: KB articles (Markdown), incidents (JSON), CMDB (YAML), deployments (JSON).

KB article format (one ``.md`` file per article)::

    ---
    id: KB-0213
    title: HikariCP connection pool exhaustion
    category: Resource
    apps: [payments-api]
    signatures: ["Connection is not available, request timed out", "HikariPool"]
    tags: [database, connection-pool]
    ---
    ## Symptoms
    ...
    ## Cause
    ...
    ## Diagnostic steps
    1. ...
    ## Resolution steps
    1. [change] Restore ... through the standard change process.
    ## Verification
    ...
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from error_log_analyzer.config import PROJECT_ROOT
from error_log_analyzer.knowledge.base import Provider
from error_log_analyzer.models import AppMeta, Deployment, Incident, KBArticle
from error_log_analyzer.pipeline.parse import parse_timestamp

_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.S)
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)
_LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(.*)$")


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _list_items(text: str) -> list[str]:
    items: list[str] = []
    for line in text.splitlines():
        m = _LIST_ITEM.match(line)
        if m:
            items.append(m.group(1).strip())
        elif items and line.startswith("   ") and line.strip():
            items[-1] += " " + line.strip()
    return items


def parse_kb_markdown(text: str, source: str = "local", url: str | None = None) -> KBArticle:
    m = _FRONT_MATTER.match(text.lstrip("﻿"))
    meta: dict[str, Any] = {}
    body = text
    if m:
        meta = yaml.safe_load(m.group(1)) or {}
        body = m.group(2)
    sections: dict[str, str] = {}
    parts = _HEADING.split(body)
    for i in range(1, len(parts), 2):
        sections[parts[i].strip().lower()] = parts[i + 1].strip()

    def section(*names: str) -> str:
        for n in names:
            for key, value in sections.items():
                if key.startswith(n):
                    return value
        return ""

    return KBArticle(
        id=str(meta.get("id", "")),
        title=str(meta.get("title", "")),
        category=str(meta.get("category", "")),
        apps=list(meta.get("apps", []) or []),
        signatures=[str(s) for s in meta.get("signatures", []) or []],
        tags=[str(t) for t in meta.get("tags", []) or []],
        symptoms=section("symptom"),
        cause=section("cause", "root cause"),
        diagnostic_steps=_list_items(section("diagnos")),
        resolution_steps=_list_items(section("resolution", "fix", "remediation")),
        verification=section("verif"),
        body=body.strip(),
        source=source,
        url=url or meta.get("url"),
    )


class LocalProvider(Provider):
    """Serves whatever local files are configured:

    ``kb_dir`` (Markdown articles), ``incidents_file`` (JSON list), ``apps_file`` (YAML),
    ``deployments_file`` (JSON list).
    """

    type = "local"

    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        self.serves = {k for k, key in (("kb", "kb_dir"), ("incidents", "incidents_file"),
                                        ("cmdb", "apps_file"), ("changes", "deployments_file")) if config.get(key)}

    def articles(self) -> list[KBArticle]:
        directory = self.config.get("kb_dir")
        if not directory:
            return []
        out = []
        for path in sorted(_resolve(directory).glob("*.md")):
            article = parse_kb_markdown(path.read_text(encoding="utf-8"), source=self.name)
            if article.id:
                out.append(article)
        return out

    def incidents(self) -> list[Incident]:
        path = self.config.get("incidents_file")
        if not path or not _resolve(path).exists():
            return []
        data = json.loads(_resolve(path).read_text(encoding="utf-8"))
        out = []
        for row in data:
            for key in ("opened_at", "resolved_at"):
                if row.get(key):
                    row[key] = parse_timestamp(row[key])
            row.setdefault("source", self.name)
            out.append(Incident.model_validate(row))
        return out

    def apps(self) -> list[AppMeta]:
        path = self.config.get("apps_file")
        if not path or not _resolve(path).exists():
            return []
        data = yaml.safe_load(_resolve(path).read_text(encoding="utf-8")) or {}
        rows = data.get("apps", data) if isinstance(data, dict) else data
        return [AppMeta.model_validate({**row, "source": self.name}) for row in rows]

    def deployments(self, since: datetime | None = None) -> list[Deployment]:
        path = self.config.get("deployments_file")
        if not path or not _resolve(path).exists():
            return []
        out = []
        for row in json.loads(_resolve(path).read_text(encoding="utf-8")):
            row["time"] = parse_timestamp(row["time"])
            dep = Deployment.model_validate({**row, "source": self.name})
            if since is None or dep.time >= since:
                out.append(dep)
        return out
