from __future__ import annotations

import logging
from datetime import timedelta

from logsage.connectors._common import (
    build_query_string, collect_secrets, get_path, render_template, safe_config, scrub, template_context,
)
from logsage.connectors.base import LogSource
from logsage.connectors.registry import build_source
from logsage.models import ConnectionStatus

from .conftest import SECRET, T0, make_query


def test_get_path_nested_dotted_and_lists():
    doc = {"a": {"b": {"c": 1}}, "log.level": "ERROR", "x": {"y.z": 2}, "items": [{"v": 3}]}
    assert get_path(doc, "a.b.c") == 1
    assert get_path(doc, "log.level") == "ERROR"
    assert get_path(doc, "x.y.z") == 2
    assert get_path(doc, "items.0.v") == 3
    assert get_path(doc, "a.missing") is None and get_path(doc, "") is doc


def test_templates_keep_types_and_ignore_unknown_braces():
    ctx = template_context(make_query(services=["a", "b"], max_rows=7), "svc:a")
    out = render_template({"q": "{query}", "n": "{max_rows}", "s": "from {start_iso}", "keep": '{job="x"}',
                           "l": ["{start_ms}", "{services}"], "ns": "{end_ns}"}, ctx)
    assert out == {"q": "svc:a", "n": 7, "s": "from 2026-12-11T10:00:00.000Z", "keep": '{job="x"}',
                   "l": [1796983200000, "a,b"], "ns": 1796986800000000000}


def test_build_query_string():
    q = make_query(services=["a"], levels=["error"], text="boom", trace_ids=["t1", "t2"])
    parts = {"services": "service:{values}", "levels": "level:({values})", "text": "msg:{value}",
             "trace_ids": "trace:({values})", "or": " | "}
    assert build_query_string(q, parts, "env:prod") == "env:prod service:a level:(error) msg:boom trace:(t1 | t2)"
    assert build_query_string(make_query(native="raw query"), parts) == "raw query"
    assert build_query_string(q, None, "default") == "default"


def test_secret_collection_and_masking():
    cfg = {"url": "https://user:pw-12345@host/x", "token": SECRET, "headers": {"X-Api-Key": "hdr-secret-1"},
           "args": ["--token", "cli-secret-1", "--api-key=cli-secret-2", "--verbose"],
           "env": {"MY_PASSWORD": "env-secret-1", "LOG_LEVEL": "debug"}, "username": "bob", "password": "pw-6789"}
    secrets = collect_secrets(cfg)
    assert {SECRET, "hdr-secret-1", "cli-secret-1", "cli-secret-2", "env-secret-1", "pw-12345", "pw-6789"} <= secrets
    safe = safe_config(cfg)
    flat = str(safe)
    for s in secrets:
        assert s not in flat
    assert safe["args"][-1] == "--verbose" and safe["env"]["LOG_LEVEL"] == "debug" and safe["username"] == "bob"
    assert "host/x" in safe["url"]
    assert scrub(f"failed with {SECRET}", secrets) == "failed with ********"


def test_base_render_query_default():
    class Dummy(LogSource):
        type = "dummy"

        def test_connection(self):
            return ConnectionStatus(ok=True)

        def _fetch(self, query):
            return []

    text = Dummy("d", {}).render_query(make_query(start=T0, end=T0 + timedelta(minutes=5)))
    assert text == "dummy query 2026-12-11T10:00:00+00:00 .. 2026-12-11T10:05:00+00:00"


def test_every_source_renders_without_secrets(tmp_path):
    entries = [
        {"type": "splunk", "url": "https://s:8089", "token": SECRET},
        {"type": "elasticsearch", "url": "https://e:9200", "api_key": SECRET},
        {"type": "loki", "url": "http://l:3100", "password": SECRET, "username": "u"},
        {"type": "servicenow", "instance": "dev1", "password": SECRET, "username": "u"},
        {"type": "http", "url": "https://h/x", "params": {"api_key": SECRET, "q": "{query}"}},
        {"type": "mcp", "command": "python", "args": ["--token", SECRET], "tool": "search_logs",
         "arguments": {"q": "{query}"}},
        {"type": "file", "path": str(tmp_path)},
    ]
    for entry in entries:
        src = build_source(entry)
        text = src.render_query(src.clamp(make_query(services=["svc"], levels=["ERROR"], max_rows=5)))
        assert text and SECRET not in text, entry["type"]
        assert SECRET not in str(src.describe()), entry["type"]


def test_httpx_request_logs_are_scrubbed(caplog):
    import httpx
    import respx
    from logsage.connectors._http import HttpSession

    session = HttpSession({"params_key": SECRET}, product="X", base_url="https://h.example.com")
    caplog.set_level(logging.INFO, logger="httpx")
    with respx.mock:
        respx.get(url__regex=r"https://h\.example\.com/.*").mock(return_value=httpx.Response(200, json={}))
        session.get("/search", params={"api_key": SECRET})
    assert "h.example.com/search" in caplog.text and SECRET not in caplog.text
