from __future__ import annotations

import gzip
import json
import os
import shutil
from datetime import timedelta

import pytest

from error_log_analyzer.connectors.registry import build_source

from .conftest import FIXTURES, T0, T1, make_query


def file_source(path, **cfg):
    base = {"name": "files", "type": "file", "path": path if isinstance(path, list) else str(path)}
    base.update(cfg)
    return build_source(base)


def line(minute: int, level: str = "ERROR", msg: str = "boom", service: str = "payments-api", sec: int = 0) -> str:
    return (f"2026-12-11 10:{minute:02d}:{sec:02d},000 {level} {service} 2.3.1 prod "
            f"[trace_id=t-{minute}-{sec}] app - {msg}\n")


# -- batch read ---------------------------------------------------------------------


def test_fetch_time_window_and_stack_traces():
    src = file_source(FIXTURES / "sample_app.log")
    events = src.fetch(make_query())
    assert [e.timestamp.strftime("%H:%M") for e in events] == ["10:01", "10:02", "10:03", "10:05"]
    err = events[0]
    assert err.level == "ERROR" and err.service == "payments-api" and err.trace_id == "t-100"
    assert "HikariPool.getConnection" in err.stack_trace
    assert err.attributes["exception_type"] == "java.sql.SQLTransientConnectionException"
    assert all(e.source == "files" and e.source_type == "file" for e in events)


def test_fetch_filters_and_cap():
    src = file_source(FIXTURES / "sample_app.log")
    assert [e.level for e in src.fetch(make_query(levels=["ERROR", "FATAL"]))] == ["ERROR", "ERROR", "FATAL"]
    assert [e.service for e in src.fetch(make_query(services=["orders-api"]))] == ["orders-api"]
    assert len(src.fetch(make_query(text="HEAP SPACE"))) == 1
    assert len(src.fetch(make_query(trace_ids=["t-101"]))) == 1
    assert len(src.fetch(make_query(max_rows=2))) == 2
    assert len(file_source(FIXTURES / "sample_app.log", max_rows=1).fetch(make_query())) == 1


def test_fetch_directory_glob_and_gzip(tmp_path):
    shutil.copy(FIXTURES / "sample_app.log", tmp_path / "a.log")
    with gzip.open(tmp_path / "b.log.gz", "wb") as gz:
        gz.write((FIXTURES / "sample_json.log").read_bytes())
    (tmp_path / "notes.md").write_text("2026-12-11 10:30:00 ERROR not a log file\n")
    by_dir = file_source(tmp_path).fetch(make_query())
    services = {e.service for e in by_dir}
    assert {"payments-api", "orders-api", "inventory-api"} <= services and len(by_dir) == 6
    by_glob = file_source(tmp_path / "*.log").fetch(make_query())
    assert len(by_glob) == 4
    assert len(file_source([str(tmp_path / "a.log"), str(tmp_path / "b.log.gz")]).fetch(make_query())) == 6


def test_service_defaults_to_config_then_file_name(tmp_path):
    p = tmp_path / "billing-2026-12-11.log"
    p.write_text("2026-12-11 10:10:00 ERROR something failed\n")
    assert file_source(p).fetch(make_query())[0].service == "billing"
    assert file_source(p, service="billing-svc").fetch(make_query())[0].service == "billing-svc"


def test_crlf_bom_and_invalid_bytes(tmp_path):
    p = tmp_path / "win.log"
    p.write_bytes(b"\xef\xbb\xbf" + line(5).encode().replace(b"\n", b"\r\n") + b"2026-12-11 10:06:00 ERROR bad \xff byte\r\n")
    events = file_source(p).fetch(make_query())
    assert len(events) == 2 and events[0].trace_id == "t-5-0" and not events[0].message.endswith("\r")
    assert "�" in events[1].message


def test_render_query_and_test_connection(tmp_path):
    p = tmp_path / "x.log"
    src = file_source(p)
    assert not src.test_connection().ok
    p.write_text(line(1))
    status = src.test_connection()
    assert status.ok and "1 file(s)" in status.detail
    text = src.render_query(src.clamp(make_query(levels=["error"], services=["a"])))
    assert text.startswith(f"file read {p} [2026-12-11T10:00:00.000Z .. 2026-12-11T11:00:00.000Z)")
    assert "levels=ERROR" in text and "services=a" in text
    assert src.render_tail().startswith("file tail")


# -- tail ---------------------------------------------------------------------------------


def test_tail_appended_lines_partial_line_and_idle_flush(tmp_path):
    p = tmp_path / "app.log"
    partial = line(3, msg="third record")
    p.write_text(line(1, msg="first") + line(2, msg="second") + partial[:25])
    src = file_source(p, from_start=True, idle_flush_seconds=60)
    assert [e.message for e in src.poll(now=T0)] == ["first"]  # "second" is held, partial line not read
    with open(p, "a") as fh:
        fh.write(partial[25:] + line(4, msg="fourth"))
    assert [e.message for e in src.poll(now=T0 + timedelta(seconds=10))] == ["second", "third record"]
    assert src.poll(now=T0 + timedelta(seconds=20)) == []  # "fourth" still held (not idle yet)
    flushed = src.poll(now=T0 + timedelta(seconds=90))
    assert [e.message for e in flushed] == ["fourth"]
    assert flushed[0].source == "files" and flushed[0].source_type == "file"
    assert src.poll(now=T0 + timedelta(seconds=100)) == []
    assert src.events_read == 4 and src.last_error is None


def test_tail_keeps_stack_traces_attached_across_polls(tmp_path):
    p = tmp_path / "app.log"
    p.write_text(line(1, msg="Request failed"))
    src = file_source(p, from_start=True, idle_flush_seconds=60)
    assert src.poll(now=T0) == []
    with open(p, "a") as fh:
        fh.write("java.lang.IllegalStateException: pool closed\n\tat com.demo.A.run(A.java:10)\n")
    assert src.poll(now=T0 + timedelta(seconds=5)) == []
    with open(p, "a") as fh:
        fh.write("\tat com.demo.B.call(B.java:20)\nCaused by: java.net.SocketTimeoutException: Read timed out\n")
        fh.write(line(2, level="INFO", msg="next request"))
    [ev] = src.poll(now=T0 + timedelta(seconds=10))
    assert ev.message == "Request failed"
    assert ev.stack_trace.splitlines() == ["java.lang.IllegalStateException: pool closed",
                                           "\tat com.demo.A.run(A.java:10)", "\tat com.demo.B.call(B.java:20)",
                                           "Caused by: java.net.SocketTimeoutException: Read timed out"]
    assert ev.attributes["exception_type"] == "java.net.SocketTimeoutException"


def test_tail_truncation_and_rotation(tmp_path):
    p = tmp_path / "app.log"
    p.write_text(line(1, msg="old-1") + line(2, msg="old-2"))
    src = file_source(p, from_start=True, idle_flush_seconds=60)
    assert [e.message for e in src.poll(now=T0)] == ["old-1"]
    # truncated in place (copytruncate): read from the start again, held record is flushed first
    p.write_text(line(3, msg="new-1") + line(4, msg="new-2"))
    assert [e.message for e in src.poll(now=T0 + timedelta(seconds=5))] == ["old-2", "new-1"]
    # renamed and recreated with more bytes than the old offset (create mode): detected by identity
    os.replace(p, tmp_path / "app.log.1")
    p.write_text(line(5, msg="rotated-1") + line(6, msg="rotated-2" + "x" * 300) + line(7, msg="rotated-3"))
    assert [e.message.split("x")[0] for e in src.poll(now=T0 + timedelta(seconds=10))] == \
        ["new-2", "rotated-1", "rotated-2"]


def test_tail_first_poll_reads_lookback_window_only(tmp_path):
    p = tmp_path / "app.log"
    p.write_text(line(0, msg="too old").replace("10:00", "08:00") + line(50, msg="recent") + line(55, msg="latest"))
    src = file_source(p, idle_flush_seconds=0)
    events = src.poll(now=T0 + timedelta(hours=1), lookback=timedelta(minutes=30))
    assert [e.message for e in events] == ["recent", "latest"]


def test_tail_respects_levels_services_and_max_rows(tmp_path):
    p = tmp_path / "app.log"
    p.write_text("".join(line(i, level="ERROR" if i % 2 else "INFO", msg=f"m{i}") for i in range(1, 11)))
    src = file_source(p, from_start=True, idle_flush_seconds=0, levels=["error"], max_rows=2)
    first = src.poll(now=T0)
    assert [e.message for e in first] == ["m1", "m3"]
    assert [e.message for e in src.poll(now=T0)] == ["m5", "m7"]  # backlog drained over polls
    assert [e.message for e in src.poll(now=T0)] == ["m9"]
    other = file_source(p, from_start=True, idle_flush_seconds=0, services=["orders-api"])
    assert other.poll(now=T0) == []


def test_tail_json_lines_and_new_files_in_directory(tmp_path):
    src = file_source(tmp_path, from_start=True, idle_flush_seconds=0)
    assert src.poll(now=T0) == []
    (tmp_path / "svc.json").write_text("\n".join(json.dumps(
        {"timestamp": f"2026-12-11T10:0{i}:00Z", "level": "error", "service": "inv", "message": f"j{i}"})
        for i in range(3)) + "\n")
    assert [e.message for e in src.poll(now=T0)] == ["j0", "j1", "j2"]


def test_tail_deleted_file_flushes_held_record(tmp_path):
    p = tmp_path / "gone.log"
    p.write_text(line(1, msg="last words"))
    src = file_source(tmp_path / "*.log", from_start=True, idle_flush_seconds=60)
    assert src.poll(now=T0) == []
    p.unlink()
    assert [e.message for e in src.poll(now=T0)] == ["last words"]


def test_poll_error_is_recorded(tmp_path, monkeypatch):
    src = file_source(tmp_path)

    def boom(*a, **k):
        raise PermissionError("denied")

    monkeypatch.setattr(src, "resolve_files", boom)
    with pytest.raises(PermissionError):
        src.poll(now=T1)
    assert src.last_error == "PermissionError: denied"
