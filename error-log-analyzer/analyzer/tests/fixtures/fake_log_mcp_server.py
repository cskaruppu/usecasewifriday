"""A fake log-search MCP server for connector tests (stdio by default, ``--http PORT`` for streamable HTTP).

Tools:
* ``search_logs(query, start, end, limit)`` -> {"results": [...], "total": n}  (structured JSON)
* ``tail_lines(limit)`` -> plain text log lines (unstructured)
* ``search_logs_text(query, start, end, limit)`` -> the same JSON as text content only
* ``broken_search()`` -> always fails (tool error)
* ``env_probe()`` -> whether FAKE_LOG_TOKEN reached the server process
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

BASE = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)

EVENTS: list[dict[str, Any]] = [
    {"ts": (BASE + timedelta(minutes=1)).isoformat(), "severity": "ERROR", "app": "payments-api",
     "msg": "Connection is not available, request timed out after 30000ms", "trace": "trace-aaa",
     "region": "eu-west-1"},
    {"ts": (BASE + timedelta(minutes=2)).isoformat(), "severity": "WARN", "app": "payments-api",
     "msg": "Slow query took 2300 ms", "trace": "trace-bbb", "region": "eu-west-1"},
    {"ts": (BASE + timedelta(minutes=3)).isoformat(), "severity": "ERROR", "app": "orders-api",
     "msg": "Upstream payments-api returned 503", "trace": "trace-ccc", "region": "eu-west-1"},
    {"ts": (BASE + timedelta(minutes=4)).isoformat(), "severity": "INFO", "app": "orders-api",
     "msg": "Order 1234 created", "trace": "trace-ddd", "region": "eu-west-1"},
    {"ts": (BASE + timedelta(hours=3)).isoformat(), "severity": "FATAL", "app": "payments-api",
     "msg": "Out of memory", "trace": "trace-eee", "region": "eu-west-1"},
]

server = MCPServer("TCS AI-Driven Application Error Log Analyzer - fake log server")


def _select(query: str, start: str, end: str, limit: int) -> list[dict[str, Any]]:
    out = []
    for ev in EVENTS:
        if start and ev["ts"] < datetime.fromisoformat(start.replace("Z", "+00:00")).isoformat():
            continue
        if end and ev["ts"] >= datetime.fromisoformat(end.replace("Z", "+00:00")).isoformat():
            continue
        if query:
            terms = [t for t in query.split() if t]
            blob = json.dumps(ev).lower()
            if not all(t.lower().split(":", 1)[-1] in blob for t in terms):
                continue
        out.append(ev)
    return out[: max(0, int(limit))]


@server.tool()
def search_logs(query: str = "", start: str = "", end: str = "", limit: int = 100) -> dict[str, Any]:
    """Search log events between start and end (ISO 8601). Read-only."""
    rows = _select(query, start, end, limit)
    return {"results": rows, "total": len(rows)}


@server.tool(structured_output=False)
def search_logs_text(query: str = "", start: str = "", end: str = "", limit: int = 100) -> str:
    """Same as search_logs but returns JSON as text content only."""
    return json.dumps({"results": _select(query, start, end, limit)})


@server.tool(structured_output=False)
def tail_lines(limit: int = 10) -> str:
    """Raw log lines (text)."""
    lines = [
        "2026-12-11 10:01:00,000 ERROR payments-api 2.3.1 prod [trace_id=t-1] db.pool - "
        "Connection is not available, request timed out",
        "2026-12-11 10:02:00,000 INFO payments-api 2.3.1 prod [trace_id=t-2] web - GET /health 200",
    ]
    return "\n".join(lines[:limit])


@server.tool()
def broken_search() -> str:
    """Always fails."""
    raise ToolError("backend unavailable")


@server.tool()
def env_probe() -> dict[str, Any]:
    """Reports whether the configured environment reached the server."""
    return {"token_seen": bool(os.environ.get("FAKE_LOG_TOKEN"))}


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--http":
        server.run("streamable-http", host="127.0.0.1", port=int(sys.argv[2]))
    else:
        server.run()
