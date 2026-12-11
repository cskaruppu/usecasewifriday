"""Sample dump: what the analyzer reads from each configured log source, and what it keeps.

    python -m error_log_analyzer sample-dump --config config/live.yaml --minutes 30 --rows 20

For every source it writes, under ``--out``:

* ``query.txt``        the native query the connector sends (SPL, Elasticsearch query DSL, LogQL, ...)
* ``events.jsonl``     the events in the analyzer's common schema, after PII masking (what is stored)
* ``raw-http.json``    with ``--raw`` only: every HTTP request and the platform's unmasked response
* ``raw-lines.log``    with ``--raw`` only, for file sources: the original log records

plus ``README.md``: a summary with event counts, which schema fields each source filled in, and
what masking replaced. Use it after connecting a platform to confirm the field mapping before
turning on polling.

Raw output is the platform's data before masking. Write it only for synthetic or non-production
data, or to a location your data-handling rules allow.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from error_log_analyzer.config import Settings
from error_log_analyzer.connectors._common import scrub, to_utc
from error_log_analyzer.connectors._http import HttpSession
from error_log_analyzer.connectors.base import LogSource
from error_log_analyzer.connectors.registry import build_source
from error_log_analyzer.models import LogEvent, LogQuery, utcnow
from error_log_analyzer.pipeline.mask import Masker, MaskResult

FIELDS = ("service", "level", "trace_id", "host", "env", "version", "stack_trace")
MAX_BODY = 2_000_000  # characters of one recorded response


class _HttpRecorder:
    """httpx response hook: keeps each request and its response body, secrets scrubbed."""

    def __init__(self, secrets: set[str]):
        self.secrets = secrets
        self.calls: list[dict[str, Any]] = []

    def _clean(self, text: str) -> str:
        return scrub(text, self.secrets) if self.secrets else text

    def __call__(self, resp: httpx.Response) -> None:
        resp.read()  # buffer the body; the connector still iterates it afterwards
        req = resp.request
        try:
            sent = req.content.decode("utf-8", "replace") if req.content else None
        except httpx.RequestNotRead:
            sent = None
        text = resp.text[:MAX_BODY]
        body: Any
        try:
            body = json.loads(text)
        except ValueError:
            lines = [ln for ln in text.splitlines() if ln.strip()]
            try:  # newline-delimited JSON (Splunk search export)
                body = [json.loads(ln) for ln in lines]
            except ValueError:
                body = text
        self.calls.append({
            "request": {"method": req.method, "url": self._clean(str(req.url)),
                        "body": self._clean(sent) if sent else None},
            "status": resp.status_code,
            "content_type": resp.headers.get("content-type"),
            "response": json.loads(self._clean(json.dumps(body))) if self.secrets else body,
        })


def _attach_recorder(src: LogSource) -> _HttpRecorder | None:
    http = getattr(src, "http", None)
    if http is None:  # ServiceNow keeps its session on a Table API client
        http = getattr(getattr(src, "client", None), "http", None)
    if not isinstance(http, HttpSession):
        return None
    rec = _HttpRecorder(http.secrets)
    http.client.event_hooks["response"].append(rec)
    return rec


def dump_source(src: LogSource, out: Path, *, start: datetime, end: datetime, rows: int, raw: bool,
                masker: Masker, levels: list[str]) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    query = LogQuery(start=start, end=end, levels=src.poll_levels or levels, max_rows=rows)
    info: dict[str, Any] = {"name": src.name, "type": src.type, "events": 0, "error": None}
    rec = _attach_recorder(src) if raw else None
    try:
        native = src.render_query(src.clamp(query))
    except Exception as exc:  # noqa: BLE001
        native = f"(could not render: {exc})"
    (out / "query.txt").write_text(
        f"# {src.type} source '{src.name}'\n# window {to_utc(start).isoformat()} .. {to_utc(end).isoformat()}, "
        f"levels {query.levels or 'all'}, at most {rows} events\n\n{native}\n", encoding="utf-8")
    try:
        events: list[LogEvent] = src.fetch(query)
    except Exception as exc:  # noqa: BLE001 - report and carry on with the next source
        info["error"] = f"{type(exc).__name__}: {exc}"
        events = []
    if rec is not None:
        (out / "raw-http.json").write_text(json.dumps(rec.calls, indent=2, ensure_ascii=False, default=str),
                                           encoding="utf-8")
    if raw and src.type == "file":
        (out / "raw-lines.log").write_text("\n".join(ev.raw or ev.message for ev in events) + "\n",
                                           encoding="utf-8")
    masked_counts: Counter[str] = Counter()
    filled: Counter[str] = Counter()
    with (out / "events.jsonl").open("w", encoding="utf-8") as fh:
        for ev in events:
            res = MaskResult()
            masker.mask_event(ev, res)
            masked_counts.update(res.counts)
            for f in FIELDS:
                if getattr(ev, f) not in (None, "", "unknown"):
                    filled[f] += 1
            fh.write(json.dumps(ev.model_dump(mode="json"), ensure_ascii=False) + "\n")
    info.update(events=len(events), filled=dict(filled), masked=dict(masked_counts),
                services=sorted({ev.service for ev in events}),
                levels=dict(Counter(ev.level for ev in events)))
    return info


def _summary(results: list[dict[str, Any]], start: datetime, end: datetime, raw: bool) -> str:
    lines = ["# Sample dump", "",
             f"Window {to_utc(start):%Y-%m-%d %H:%M} to {to_utc(end):%Y-%m-%d %H:%M} UTC. "
             f"Each folder holds `query.txt` (the native query sent), `events.jsonl` (events in the common schema, "
             f"after masking)" + (" and the unmasked raw platform response (`raw-http.json` or `raw-lines.log`)."
                                 if raw else "."), "",
             "| Source | Type | Events | Services | Levels | " + " | ".join(FIELDS) + " | Masked |",
             "|---|---|---|---|---|" + "---|" * len(FIELDS) + "---|"]
    for r in results:
        if r.get("error"):
            lines.append(f"| {r['name']} | {r['type']} | error: {r['error'][:120]} |" + " |" * (len(FIELDS) + 3))
            continue
        n = r["events"] or 1
        cov = " | ".join(f"{100 * r['filled'].get(f, 0) // n}%" if r["events"] else "-" for f in FIELDS)
        masked = ", ".join(f"{k} {v}" for k, v in sorted(r["masked"].items())) or "none"
        levels = ", ".join(f"{k} {v}" for k, v in sorted(r["levels"].items()))
        lines.append(f"| {r['name']} | {r['type']} | {r['events']} | {', '.join(r['services'])} | {levels} | "
                     f"{cov} | {masked} |")
    lines += ["", "The percentages show how many events had each field filled in. A low value for `service`, "
              "`level` or `trace_id` usually means the connector's field mapping (`service_field`, `level_field`, "
              "`trace_field`, `service_label`) needs to point at your platform's field names.", ""]
    return "\n".join(lines)


def sample_dump(settings: Settings, out: Path, *, names: list[str] | None = None, minutes: int = 30,
                rows: int = 20, raw: bool = False, end: datetime | None = None) -> list[dict[str, Any]]:
    end = end or utcnow()
    start = end - timedelta(minutes=minutes)
    masker = Masker(settings.masking.mask_ips, settings.masking.presidio)
    levels = [lvl.upper() for lvl in settings.engine.analyze_levels]
    results = []
    for entry in settings.sources:
        name = entry.get("name") or entry.get("type")
        if names and name not in names:
            continue
        if not names and not entry.get("enabled", True):
            continue
        try:
            src = build_source(entry)
        except Exception as exc:  # noqa: BLE001
            results.append({"name": name, "type": entry.get("type"), "events": 0, "error": f"{type(exc).__name__}: {exc}"})
            continue
        try:
            results.append(dump_source(src, out / str(name), start=start, end=end, rows=rows, raw=raw,
                                       masker=masker, levels=levels))
        finally:
            try:
                src.close()
            except Exception:  # noqa: BLE001
                pass
    out.mkdir(parents=True, exist_ok=True)
    (out / "README.md").write_text(_summary(results, start, end, raw), encoding="utf-8")
    return results
