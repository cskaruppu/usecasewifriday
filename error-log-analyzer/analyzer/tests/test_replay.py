"""Replay of static log files as a live feed (no network: HEC is faked)."""

import json
from datetime import datetime, timezone

import httpx

from error_log_analyzer.demo.replay import (
    FileTarget, SplunkHECTarget, find_stamp, read_records, replay, restamp, schedule,
)

NEW = datetime(2026, 12, 11, 9, 30, 5, 123000, tzinfo=timezone.utc)


def test_timestamps_in_common_formats_are_found_and_replaced():
    cases = {
        "2026-10-02 10:00:01,250 ERROR order-service timeout": "2026-12-11 09:30:05,123 ERROR order-service timeout",
        "2026-10-02T10:00:01.250Z level=error msg=x": "2026-12-11T09:30:05.123Z level=error msg=x",
        '10.0.0.1 - - [02/Oct/2026:10:00:01 +0000] "GET / HTTP/1.1" 503 12':
            '10.0.0.1 - - [11/Dec/2026:09:30:05 +0000] "GET / HTTP/1.1" 503 12',
        "10-02-2026 10:00:01.250 +0000 ERROR TcpOutputProc - x": "12-11-2026 09:30:05.123 +0000 ERROR TcpOutputProc - x",
    }
    for old, new in cases.items():
        st = find_stamp(old)
        assert st is not None, old
        assert restamp(old, st, NEW) == new
    js = '{"@timestamp": "2026-10-02T10:00:01.250Z", "level": "ERROR", "message": "pool"}'
    out = json.loads(restamp(js, find_stamp(js), NEW))
    assert out["@timestamp"] == "2026-12-11T09:30:05.123Z" and out["message"] == "pool"
    assert find_stamp("no time here") is None


def test_stack_lines_stay_with_their_record_and_spacing_is_kept(tmp_path):
    f = tmp_path / "a.log"
    f.write_text("2026-10-02 10:00:00 ERROR boom\n    at x.y(Z.java:1)\n2026-10-02 10:00:30 WARN slow\n"
                 "2026-10-02 12:00:00 ERROR later\n")
    recs = read_records(f)
    assert len(recs) == 3 and recs[0].endswith("at x.y(Z.java:1)")
    plan = schedule(recs, speed=10, max_gap=60)
    assert [round(o, 1) for o, _, _ in plan] == [0.0, 3.0, 63.0]  # 30 s / 10; 2 h / 10 capped at 60 s


def test_replay_sends_to_splunk_hec_with_current_time(tmp_path):
    got = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Splunk tkn"
        got.extend(json.loads(ln) for ln in request.content.decode().splitlines())
        return httpx.Response(200, json={"text": "Success", "code": 0})

    target = SplunkHECTarget("https://hec:8088", "tkn", "main", "payments-api", "ela:replay",
                             transport=httpx.MockTransport(handler))
    t = [0.0]
    n = replay(["2026-10-02 10:00:00 ERROR a", "2026-10-02 10:00:02 ERROR b"], target, speed=1,
               clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: NEW)
    assert n == 2 and [g["event"] for g in got] == ["2026-12-11 09:30:05 ERROR a", "2026-12-11 09:30:05 ERROR b"]
    assert got[0]["source"] == "payments-api" and got[0]["time"] == round(NEW.timestamp(), 3)
    assert t[0] == 2.0  # waited the original 2 s between the lines


def test_replay_to_file_for_the_file_source(tmp_path):
    out = tmp_path / "live" / "replay.log"
    n = replay(["2026-10-02 10:00:00 ERROR a"], FileTarget(str(out)), clock=lambda: 0.0, sleep=lambda s: None,
               now=lambda: NEW)
    assert n == 1 and out.read_text() == "2026-12-11 09:30:05 ERROR a\n"
