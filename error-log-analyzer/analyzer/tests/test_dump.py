"""sample-dump: native query, masked events, optional raw responses, no secrets on disk."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import respx

from error_log_analyzer.config import Settings
from error_log_analyzer.dump import sample_dump

FIXTURES = Path(__file__).parent / "fixtures"
END = datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc)
SECRET = "c2VjcmV0LWFwaS1rZXktZm9yLXRlc3Rz"


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_file_source_dump_masks_stored_events_and_keeps_raw_apart(tmp_path):
    log = tmp_path / "logs" / "payments-api.log"
    log.parent.mkdir()
    log.write_text(
        '{"timestamp":"2026-12-11T10:10:00Z","level":"ERROR","service":"payments-api","trace_id":"t1",'
        '"message":"refund failed for jane.doe@example.com from 10.1.2.3"}\n'
        '{"timestamp":"2026-12-11T10:11:00Z","level":"INFO","service":"payments-api","message":"ok"}\n',
        encoding="utf-8")
    settings = Settings(sources=[{"name": "files", "type": "file", "path": str(log.parent)}])
    out = tmp_path / "dump"
    [res] = sample_dump(settings, out, minutes=60, rows=10, raw=True, end=END)

    assert res["error"] is None and res["events"] == 1  # INFO is below the default WARN+ levels
    [ev] = _read_jsonl(out / "files" / "events.jsonl")
    assert ev["message"] == "refund failed for <EMAIL> from <IP>" and ev["trace_id"] == "t1"
    assert "jane.doe@example.com" not in (out / "files" / "events.jsonl").read_text(encoding="utf-8")
    assert "jane.doe@example.com" in (out / "files" / "raw-lines.log").read_text(encoding="utf-8")
    assert "file read" in (out / "files" / "query.txt").read_text(encoding="utf-8")
    summary = (out / "README.md").read_text(encoding="utf-8")
    assert "| files | file | 1 |" in summary and "EMAIL 1" in summary


def test_without_raw_nothing_unmasked_is_written(tmp_path):
    log = tmp_path / "app.log"
    log.write_text('{"timestamp":"2026-12-11T10:10:00Z","level":"ERROR","service":"a","message":"x a@b.example"}\n',
                   encoding="utf-8")
    settings = Settings(sources=[{"name": "f", "type": "file", "path": str(log)}])
    sample_dump(settings, tmp_path / "dump", minutes=60, raw=False, end=END)
    assert sorted(p.name for p in (tmp_path / "dump" / "f").iterdir()) == ["events.jsonl", "query.txt"]


@respx.mock
def test_http_source_records_request_and_response_without_secrets(tmp_path):
    respx.post(url__regex=r"https://es\.test:9200/logs-(\*|%2A)/_search.*").mock(
        return_value=httpx.Response(200, json=json.loads((FIXTURES / "es_search.json").read_text())))
    settings = Settings(sources=[{"name": "elk", "type": "elasticsearch", "url": "https://es.test:9200",
                                  "index": "logs-*", "api_key": SECRET}])
    out = tmp_path / "dump"
    [res] = sample_dump(settings, out, minutes=60, rows=10, raw=True, end=END)

    assert res["error"] is None and res["events"] > 0
    calls = json.loads((out / "elk" / "raw-http.json").read_text(encoding="utf-8"))
    assert calls[0]["request"]["method"] == "POST" and "_search" in calls[0]["request"]["url"]
    assert json.loads(calls[0]["request"]["body"])["query"]["bool"]  # the DSL that was sent
    assert calls[0]["response"]["hits"]["hits"][0]["_source"]["service"]["name"] == "payments-api"
    assert SECRET not in "".join(p.read_text(encoding="utf-8") for p in (out / "elk").iterdir())
    assert '"query"' in (out / "elk" / "query.txt").read_text(encoding="utf-8")


def test_a_failing_source_is_reported_and_others_still_run(tmp_path):
    log = tmp_path / "app.log"
    log.write_text('{"timestamp":"2026-12-11T10:10:00Z","level":"ERROR","service":"a","message":"boom"}\n',
                   encoding="utf-8")
    settings = Settings(sources=[{"name": "broken", "type": "splunk", "url": "not-a-url"},
                                 {"name": "f", "type": "file", "path": str(log)}])
    results = sample_dump(settings, tmp_path / "dump", minutes=60, end=END)
    assert [r["name"] for r in results] == ["broken", "f"]
    assert results[0]["error"] and results[1]["events"] == 1
    assert "error:" in (tmp_path / "dump" / "README.md").read_text(encoding="utf-8")
