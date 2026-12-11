from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from error_log_analyzer.config import Settings
from error_log_analyzer.models import KBArticle

T0 = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)

KB = """---
id: KB-9001
title: Database connection pool exhausted (HikariCP)
category: Resource
apps: [payments-api]
signatures: ["Connection is not available, request timed out", "HikariPool"]
tags: [database, pool, hikari]
---
## Symptoms
Requests fail with SQLTransientConnectionException: HikariPool Connection is not available, request timed out.

## Cause
The pool is too small for the load, or connections leak after a code change.

## Diagnostic steps
1. Check active, idle and waiting counts on the pool metrics.
2. Look for long-running queries holding connections.

## Resolution steps
1. [change] Roll back the release if the pool size changed in it.
2. [change] Raise maximumPoolSize to the documented value.

## Verification
Waiting count returns to 0 and the error rate drops to baseline.
"""

ROLLBACK = """---
id: RB-9007
title: Rollback runbook for payments-api releases
category: Configuration
apps: [payments-api]
tags: [rollback, release, runbook]
---
## Resolution steps
1. [change] Redeploy the previous version with the release pipeline.
"""


def demo_lines(n: int = 60) -> list[str]:
    """payments-api deploys 2.3.1 half way; pool errors start right after and spill into order-service."""
    lines = []
    for i in range(n):
        ts = T0 + timedelta(seconds=30 * i)
        ver = "2.3.0" if i < n // 2 else "2.3.1"
        tid = f"{i:032x}"
        lines.append(json.dumps({"@timestamp": ts.isoformat(), "level": "INFO", "service": "payments-api",
                                 "version": ver, "env": "prod", "trace_id": tid,
                                 "message": f"Processed payment {i} for user jane.doe{i}@example.com"}))
        if i >= n // 2 + 2:
            lines.append(json.dumps({
                "@timestamp": ts.isoformat(), "level": "ERROR", "service": "payments-api", "version": ver,
                "env": "prod", "trace_id": tid,
                "message": f"HikariPool-1 - Connection is not available, request timed out after 30000ms "
                           f"(total=10, active=10, idle=0, waiting={i})",
                "error": {"type": "java.sql.SQLTransientConnectionException",
                          "stack_trace": "java.sql.SQLTransientConnectionException: HikariPool-1\n\tat "
                                         "com.zaxxer.hikari.pool.HikariPool.createTimeoutException(HikariPool.java:696)"}}))
            lines.append(json.dumps({"@timestamp": (ts + timedelta(seconds=1)).isoformat(), "level": "ERROR",
                                     "service": "order-service", "version": "1.8.0", "env": "prod", "trace_id": tid,
                                     "message": "Payment call failed: 503 Service Unavailable from payments-api"}))
    return lines


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-9001.md").write_text(KB, encoding="utf-8")
    (kb / "RB-9007.md").write_text(ROLLBACK, encoding="utf-8")
    (tmp_path / "apps.yaml").write_text(yaml.safe_dump({"apps": [
        {"service": "payments-api", "display_name": "Payments API", "owner_team": "Payments Platform", "criticality": 1},
        {"service": "order-service", "display_name": "Orders", "owner_team": "Commerce", "criticality": 2}]}))
    (tmp_path / "incidents.json").write_text(json.dumps([{
        "id": "INC-90001", "title": "payments-api pool exhaustion after release", "category": "Resource",
        "service": "payments-api", "description": "HikariPool Connection is not available, request timed out",
        "resolution": "Rolled back to the previous release; pool size restored.",
        "error_signature": "Connection is not available, request timed out",
        "opened_at": "2026-10-02T10:00:00Z", "resolved_at": "2026-10-02T10:42:00Z"}]))
    return Settings.model_validate({
        "state_dir": str(tmp_path / "state"),
        "engine": {"clock": "data", "guide_delay_seconds": 0, "labelled_templates": str(tmp_path / "none.csv")},
        # keep tests away from the project's own state folder (approved knowledge, integrations)
        "knowledge_governance": {"approved_dir": str(tmp_path / "kb-approved")},
        "integrations_file": str(tmp_path / "integrations.yaml"),
        "security": {"users_file": str(Path(__file__).resolve().parents[1] / "config" / "users.yaml")},
        "knowledge": [{"name": "local", "type": "local", "kb_dir": str(kb), "apps_file": str(tmp_path / "apps.yaml"),
                       "incidents_file": str(tmp_path / "incidents.json")}],
    })


@pytest.fixture
def kb_article() -> KBArticle:
    from error_log_analyzer.knowledge.local import parse_kb_markdown

    return parse_kb_markdown(KB)
