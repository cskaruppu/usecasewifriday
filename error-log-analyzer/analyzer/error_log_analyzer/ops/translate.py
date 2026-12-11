"""Show a question as the query each log platform would run: SPL, Elasticsearch query DSL and LogQL.

The text comes from the connectors' own query builders, so what is shown is exactly what a live
query would send. A platform that is connected uses its configured index, fields and caps; one
that is not uses the connector defaults, marked as an example.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.models import LogQuery

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine

TARGETS = (
    ("splunk", "Splunk", "SPL", {"url": "https://splunk.example:8089"}),
    ("elasticsearch", "Elasticsearch", "Query DSL", {"url": "https://elastic.example:9200", "index": "logs-*"}),
    ("loki", "Loki", "LogQL", {"url": "http://loki.example:3100"}),
)
_ALIASES = {"opensearch": "elasticsearch"}


def translate(engine: "Engine", query: LogQuery) -> list[dict[str, Any]]:
    connected: dict[str, Any] = {}
    for src in engine.sources.values():
        kind = _ALIASES.get(src.type, src.type)
        if src.enabled and kind not in connected:
            connected[kind] = src
    out = []
    for kind, platform, language, example in TARGETS:
        src = connected.get(kind)
        live = src is not None
        try:
            if src is None:
                src = build_source({"name": f"example-{kind}", "type": kind, **example})
            q = src.clamp(query)
            text = src.render_query(q)
            note = None
            if q.start > query.start:
                hours = (q.end - q.start).total_seconds() / 3600
                note = f"time range capped at {hours:g} h by the source's max_window"
        except Exception as exc:  # noqa: BLE001 - a bad source config should not break the answer
            text, note = "", f"could not render: {str(exc)[:160]}"
        out.append({"platform": platform, "language": language, "query": text, "note": note,
                    "source": src.name if live and src is not None else None, "connected": live})
    return out
