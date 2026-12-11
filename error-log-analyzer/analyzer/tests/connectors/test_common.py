from __future__ import annotations

import logging
from datetime import timedelta

from error_log_analyzer.connectors._common import (
    build_query_string, collect_secrets, get_path, render_template, safe_config, scrub, template_context,
)
from error_log_analyzer.connectors.base import LogSource
from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.models import ConnectionStatus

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
    from error_log_analyzer.connectors._http import HttpSession

    session = HttpSession({"params_key": SECRET}, product="X", base_url="https://h.example.com")
    caplog.set_level(logging.INFO, logger="httpx")
    with respx.mock:
        respx.get(url__regex=r"https://h\.example\.com/.*").mock(return_value=httpx.Response(200, json={}))
        session.get("/search", params={"api_key": SECRET})
    assert "h.example.com/search" in caplog.text and SECRET not in caplog.text


def test_example_config_builds_every_connector_type():
    import yaml

    from error_log_analyzer.config import PROJECT_ROOT, expand_env
    from error_log_analyzer.connectors.registry import build_sources
    from error_log_analyzer.knowledge.registry import build_provider

    raw = yaml.safe_load((PROJECT_ROOT / "config" / "examples" / "connectors.example.yaml").read_text("utf-8"))
    cfg = expand_env(raw)
    sources = build_sources(cfg["sources"], include_disabled=True)
    assert {s.type for s in sources} == {"file", "splunk", "elasticsearch", "opensearch", "loki", "servicenow",
                                         "http", "mcp"}
    for src in sources:
        text = src.render_query(src.clamp(make_query(services=["svc"], levels=["ERROR"], text="boom", max_rows=10)))
        assert text
    providers = [build_provider(e) for e in cfg["knowledge"]]
    assert providers[0].serves == {"kb", "incidents", "cmdb", "changes"}
    dd = next(s for s in sources if s.name == "datadog")
    _params, body = dd.build_request(dd.clamp(make_query(services=["a"], levels=["FATAL"], max_rows=5000)))
    assert body["page"]["limit"] == 1000
    assert body["filter"]["query"] == "env:prod service:(a) status:(critical OR emergency OR alert)"
    dt = next(s for s in sources if s.name == "dynatrace")
    params, _ = dt.build_request(dt.clamp(make_query(levels=["WARN", "ERROR"], text="timeout")))
    assert params["query"] == '(status="WARN" OR status="ERROR") content="timeout"'


def test_poll_that_hits_the_row_cap_warns_instead_of_silently_skipping(caplog):
    from error_log_analyzer.models import LogEvent

    class Busy(LogSource):
        type = "busy"

        def test_connection(self):
            return ConnectionStatus(ok=True)

        def _fetch(self, query):
            return [LogEvent(timestamp=T0 + timedelta(seconds=i), service="s", level="INFO", message=f"m{i}")
                    for i in range(query.max_rows)]

    src = Busy("busy", {"max_rows": 10})
    with caplog.at_level(logging.WARNING):
        src.poll(now=T0 + timedelta(minutes=1))
    assert "10-row cap" in src.last_warning and "levels: [WARN, ERROR, FATAL]" in src.last_warning
    assert src.describe()["last_warning"] == src.last_warning
    assert any("row cap" in r.message for r in caplog.records)
    filtered = Busy("busy", {"max_rows": 10, "levels": ["WARN", "ERROR"]})
    filtered.poll(now=T0 + timedelta(minutes=1))
    assert "levels:" not in filtered.last_warning  # already filtered: only the other remedies are suggested
