from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import httpx
import pytest

from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.registry import build_source

from .conftest import FIXTURES, SECRET, make_query

SERVER = str(FIXTURES / "fake_log_mcp_server.py")
FIELD_MAP = {"timestamp": "ts", "level": "severity", "service": "app", "message": "msg", "trace_id": "trace"}
ARGS = {"query": "{query}", "start": "{start_iso}", "end": "{end_iso}", "limit": "{max_rows}"}


def mcp(**cfg):
    base = {"name": "fake-mcp", "type": "mcp", "transport": "stdio", "command": sys.executable, "args": [SERVER],
            "tool": "search_logs", "arguments": ARGS, "results_path": "results", "field_map": FIELD_MAP,
            "timeout_seconds": 30}
    base.update(cfg)
    return build_source(base)


def test_fetch_structured_results_over_stdio():
    src = mcp()
    events = src.fetch(make_query(max_rows=50))
    assert [e.message for e in events] == [
        "Connection is not available, request timed out after 30000ms", "Slow query took 2300 ms",
        "Upstream payments-api returned 503", "Order 1234 created"]  # the 13:00 event is outside the window
    first = events[0]
    assert first.level == "ERROR" and first.service == "payments-api" and first.trace_id == "trace-aaa"
    assert first.timestamp == datetime(2026, 12, 11, 10, 1, tzinfo=timezone.utc)
    assert first.attributes == {"region": "eu-west-1"}
    assert first.source == "fake-mcp" and first.source_type == "mcp"


def test_filters_caps_and_query_parts():
    src = mcp(query_parts={"services": "{values}"}, max_rows=10)
    events = src.fetch(make_query(services=["orders-api"], levels=["ERROR"], max_rows=1000))
    assert [(e.service, e.level) for e in events] == [("orders-api", "ERROR")]
    args = src.build_arguments(src.clamp(make_query(services=["orders-api"], max_rows=1000)))
    assert args == {"query": "orders-api", "start": "2026-12-11T10:00:00.000Z", "end": "2026-12-11T11:00:00.000Z",
                    "limit": 10}
    assert len(mcp().fetch(make_query(max_rows=2))) == 2


def test_text_json_and_text_lines_results():
    events = mcp(tool="search_logs_text").fetch(make_query())
    assert len(events) == 4 and events[0].service == "payments-api"
    lines = mcp(tool="tail_lines", arguments={"limit": 5}, results_path=None, field_map=None).fetch(make_query())
    assert [(e.level, e.service, e.trace_id) for e in lines] == [("ERROR", "payments-api", "t-1"),
                                                                 ("INFO", "payments-api", "t-2")]


def test_env_is_passed_but_never_shown():
    src = mcp(tool="env_probe", arguments={}, results_path=None, field_map=None, env={"FAKE_LOG_TOKEN": SECRET})
    data = src._run(lambda c: c.call_tool("env_probe", {}))
    assert data.structured_content == {"token_seen": True}
    assert SECRET not in json.dumps(src.describe())
    assert SECRET not in src.render_query(src.clamp(make_query()))


def test_tool_error_and_test_connection():
    with pytest.raises(ConnectorError, match="MCP tool 'broken_search' returned an error: .*backend unavailable"):
        mcp(tool="broken_search", arguments={}).fetch(make_query())
    ok = mcp().test_connection()
    assert ok.ok and "'search_logs' available" in ok.detail and "fake log server" in ok.detail
    missing = mcp(tool="no_such_tool").test_connection()
    assert not missing.ok and "not found" in missing.detail and "search_logs" in missing.detail


def test_bad_command_and_config():
    with pytest.raises(ConnectorError, match="MCP"):
        mcp(command="definitely-not-a-command-xyz").fetch(make_query())
    assert not mcp(command="definitely-not-a-command-xyz").test_connection().ok
    with pytest.raises(ConnectorError):
        build_source({"type": "mcp", "transport": "stdio", "tool": "x"})
    with pytest.raises(ConnectorError):
        build_source({"type": "mcp", "command": "python"})
    with pytest.raises(ConnectorError):
        build_source({"type": "mcp", "transport": "http", "url": "ftp://x", "tool": "t"})


def test_safe_from_worker_threads_and_running_loops():
    src = mcp()
    results: list[int] = []
    t = threading.Thread(target=lambda: results.append(len(src.fetch(make_query()))))
    t.start()
    t.join(60)
    assert results == [4]

    async def inside_loop():
        return src.fetch(make_query())

    assert len(asyncio.run(inside_loop())) == 4


def test_render_query():
    src = mcp(args=[SERVER, "--api-token", SECRET])
    text = src.render_query(src.clamp(make_query(max_rows=7)))
    assert text.startswith("MCP tool search_logs via stdio (")
    assert '"limit": 7' in text and SECRET not in text


@pytest.fixture(scope="module")
def http_server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, SERVER, "--http", str(port)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}/mcp"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            httpx.get(url, timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.skip("fake MCP HTTP server did not start")
    yield url
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_streamable_http_transport(http_server):
    src = build_source({"name": "fake-http", "type": "mcp", "transport": "http", "url": http_server,
                        "headers": {"Authorization": f"Bearer {SECRET}"}, "tool": "search_logs",
                        "arguments": ARGS, "results_path": "results", "field_map": FIELD_MAP})
    assert src.test_connection().ok
    assert len(src.fetch(make_query())) == 4
    assert SECRET not in json.dumps(src.describe())
