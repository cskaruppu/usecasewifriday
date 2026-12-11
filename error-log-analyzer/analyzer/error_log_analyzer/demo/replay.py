"""Replay a static log file as a live feed.

Sample datasets (a Splunk tutorial file, a log you exported last week, the files in docs/sample-dumps)
have old timestamps, so a platform that watches "the last few minutes" never sees them. Replay
re-sends each line with its timestamp moved to now, keeping the original gaps between lines (sped up
with ``--speed``), to Splunk HEC or to a file the File source or a forwarder tails.

    python -m error_log_analyzer.demo.generator replay docs/sample-dumps/splunk/payments-api.log \
        --to splunk --service payments-api --speed 10

The text of each line is changed only where its timestamp is; nothing else is rewritten.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

# (regex, strptime format or a parser keyword). The first match in a line is its timestamp.
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?")
_CLF = re.compile(r"\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4}")      # Apache / NGINX access logs
_SPLUNKD = re.compile(r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}\.\d{3} [+-]\d{4}")   # splunkd.log
_SYSLOG = re.compile(r"\b[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}\b")             # Dec 11 13:00:01
_EPOCH_JSON_KEYS = ("time", "ts", "timestamp", "@timestamp", "_time")


@dataclass
class Stamp:
    when: datetime
    render: Callable[[datetime], str]
    span: tuple[int, int] | None  # where it sits in the line (None: inside JSON, see json_key)
    json_key: str | None = None


def _iso_render(sample: str) -> Callable[[datetime], str]:
    sep = "T" if "T" in sample else " "
    frac = re.search(r"[.,](\d+)", sample[19:]) if len(sample) > 19 else None
    digits = len(frac.group(1)) if frac else 0
    fsep = sample[19] if frac else "."
    tz = sample[19 + (1 + digits if frac else 0):]

    def render(dt: datetime) -> str:
        out = dt.strftime(f"%Y-%m-%d{sep}%H:%M:%S")
        if digits:
            out += fsep + f"{dt.microsecond:06d}"[:digits].ljust(digits, "0")
        if tz == "Z":
            out += "Z"
        elif tz:
            out += ("+00:00" if ":" in tz else "+0000")
        return out
    return render


def _parse_iso(text: str) -> datetime:
    t = text.replace(",", ".").replace(" ", "T", 1)
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    m = re.match(r"(.*\.\d{6})\d+(.*)", t)  # Python accepts at most microseconds
    if m:
        t = m.group(1) + m.group(2)
    dt = datetime.fromisoformat(t)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def find_stamp(line: str, year: int | None = None) -> Stamp | None:
    s = line.lstrip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            for key in _EPOCH_JSON_KEYS:
                v = obj.get(key)
                if isinstance(v, (int, float)) and v > 1e9:
                    scale = 1000 if v > 1e12 else 1
                    return Stamp(datetime.fromtimestamp(v / scale, tz=timezone.utc),
                                 (lambda dt, sc=scale: dt.timestamp() * sc), None, key)  # type: ignore[arg-type,return-value]
                if isinstance(v, str) and _ISO.fullmatch(v.strip()):
                    return Stamp(_parse_iso(v.strip()), _iso_render(v.strip()), None, key)
    m = _ISO.search(line)
    if m:
        return Stamp(_parse_iso(m.group(0)), _iso_render(m.group(0)), m.span())
    m = _CLF.search(line)
    if m:
        return Stamp(datetime.strptime(m.group(0), "%d/%b/%Y:%H:%M:%S %z"),
                     lambda dt: dt.strftime("%d/%b/%Y:%H:%M:%S +0000"), m.span())
    m = _SPLUNKD.search(line)
    if m:
        return Stamp(datetime.strptime(m.group(0), "%m-%d-%Y %H:%M:%S.%f %z"),
                     lambda dt: dt.strftime("%m-%d-%Y %H:%M:%S.") + f"{dt.microsecond // 1000:03d} +0000", m.span())
    m = _SYSLOG.search(line)
    if m:
        y = year or datetime.now(timezone.utc).year
        dt = datetime.strptime(f"{y} {m.group(0)}", "%Y %b %d %H:%M:%S").replace(tzinfo=timezone.utc)
        return Stamp(dt, lambda d: d.strftime("%b %d %H:%M:%S").replace(" 0", "  ", 1)
                     if d.day < 10 else d.strftime("%b %d %H:%M:%S"), m.span())
    return None


def restamp(line: str, stamp: Stamp | None, new: datetime) -> str:
    if stamp is None:
        return line
    if stamp.json_key:
        obj = json.loads(line)
        val = stamp.render(new)
        obj[stamp.json_key] = round(val, 3) if isinstance(val, float) else val
        return json.dumps(obj, ensure_ascii=False)
    a, b = stamp.span  # type: ignore[misc]
    return line[:a] + stamp.render(new) + line[b:]


def read_records(path: Path) -> list[str]:
    """Lines of the file; a line without its own timestamp (stack trace) stays with the line above."""
    records: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        if records and find_stamp(raw) is None and (raw[:1].isspace() or raw.startswith(("at ", "Caused by", "..."))):
            records[-1] += "\n" + raw
        else:
            records.append(raw)
    return records


def schedule(records: list[str], speed: float, max_gap: float) -> list[tuple[float, str, Stamp | None]]:
    """(seconds from start, text, stamp) per record, keeping the original spacing."""
    out: list[tuple[float, str, Stamp | None]] = []
    first: datetime | None = None
    prev: datetime | None = None
    offset = 0.0
    for text in records:
        st = find_stamp(text.split("\n", 1)[0])
        if st:
            if first is None:
                first = prev = st.when
            gap = max(0.0, (st.when - prev).total_seconds()) / max(speed, 1e-6) if prev else 0.0
            offset += min(gap, max_gap)
            prev = st.when
        out.append((offset, text, st))
    return out


class _Target:
    def send(self, items: list[tuple[datetime, str]]) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class FileTarget(_Target):
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, items: list[tuple[datetime, str]]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            for _, text in items:
                f.write(text + "\n")


class SplunkHECTarget(_Target):
    def __init__(self, url: str | None, token: str | None, index: str | None, service: str, sourcetype: str,
                 verify: bool = False, transport: httpx.BaseTransport | None = None):
        self.url = (url or os.environ.get("SPLUNK_HEC_URL") or "https://localhost:8088").rstrip("/")
        self.token = token or os.environ.get("SPLUNK_HEC_TOKEN") or ""
        if not self.token:
            raise SystemExit("Set SPLUNK_HEC_TOKEN (or --splunk-token) to send to Splunk HEC")
        self.index = index or os.environ.get("SPLUNK_INDEX") or "main"
        self.service, self.sourcetype = service, sourcetype
        self.client = httpx.Client(timeout=10, verify=verify, transport=transport)

    def send(self, items: list[tuple[datetime, str]]) -> None:
        body = "\n".join(json.dumps({"time": round(when.timestamp(), 3), "host": self.service, "source": self.service,
                                     "sourcetype": self.sourcetype, "index": self.index, "event": text},
                                    ensure_ascii=False) for when, text in items)
        r = self.client.post(f"{self.url}/services/collector/event", content=body.encode("utf-8"),
                             headers={"Authorization": f"Splunk {self.token}"})
        if r.status_code != 200:
            raise RuntimeError(f"Splunk HEC answered {r.status_code}: {r.text[:200]}")

    def close(self) -> None:
        self.client.close()


def replay(records: list[str], target: _Target, *, speed: float = 1.0, max_gap: float = 10.0, loop: bool = False,
           seconds: float | None = None, clock: Callable[[], float] = time.monotonic,
           sleep: Callable[[float], None] = time.sleep, now: Callable[[], datetime] | None = None,
           batch_seconds: float = 1.0, echo: Callable[[str], None] | None = None) -> int:
    """Send ``records`` at their original pace (divided by ``speed``), stamped with the current time."""
    plan = schedule(records, speed, max_gap)
    if not plan:
        return 0
    now = now or (lambda: datetime.now(timezone.utc))
    sent = 0
    start = clock()
    rounds = 0
    while True:
        base = clock()
        batch: list[tuple[datetime, str]] = []
        batch_due = 0.0
        for offset, text, st in plan:
            due = base + offset
            if seconds is not None and due - start > seconds:
                break
            if batch and due - batch_due > batch_seconds:
                target.send(batch)
                sent += len(batch)
                batch = []
            wait = due - clock()
            if wait > 0 and not batch:
                sleep(wait)
            if not batch:
                batch_due = due
            when = now()
            first, _, rest = text.partition("\n")
            batch.append((when, restamp(first, st, when) + ("\n" + rest if rest else "")))
        if batch:
            target.send(batch)
            sent += len(batch)
        rounds += 1
        if echo:
            echo(f"round {rounds}: {sent} records sent")
        if not loop or (seconds is not None and clock() - start >= seconds):
            return sent


def add_parser(sub: Any) -> None:
    r = sub.add_parser("replay", help="re-send a static log file as a live feed (timestamps moved to now)")
    r.add_argument("file", help="log file to replay (text, JSON lines, access log, splunkd.log, syslog)")
    r.add_argument("--to", choices=["splunk", "file"], default="splunk")
    r.add_argument("--service", default=None, help="service name (Splunk source/host); default: the file name")
    r.add_argument("--sourcetype", default="ela:replay")
    r.add_argument("--speed", type=float, default=1.0, help="2 = twice as fast as the original spacing")
    r.add_argument("--max-gap", type=float, default=10.0, help="cap any pause between lines at this many seconds")
    r.add_argument("--loop", action="store_true", help="start again at the end")
    r.add_argument("--seconds", type=float, default=None, help="stop after this many seconds")
    r.add_argument("--out-file", default="data/live/replay.log", help="for --to file: file to append to")
    r.add_argument("--splunk-url", default=None, help="default $SPLUNK_HEC_URL or https://localhost:8088")
    r.add_argument("--splunk-token", default=None, help="default $SPLUNK_HEC_TOKEN")
    r.add_argument("--splunk-index", default=None, help="default $SPLUNK_INDEX or main")


def run(args: Any) -> int:
    path = Path(args.file)
    records = read_records(path)
    if not records:
        print(f"{path}: nothing to replay", file=sys.stderr)
        return 1
    service = args.service or path.stem
    target: _Target = (FileTarget(args.out_file) if args.to == "file" else
                       SplunkHECTarget(args.splunk_url, args.splunk_token, args.splunk_index, service, args.sourcetype))
    stamped = sum(1 for r in records if find_stamp(r.split("\n", 1)[0]))
    print(f"Replaying {len(records)} records from {path} ({stamped} with timestamps) to "
          f"{'file ' + args.out_file if args.to == 'file' else 'Splunk HEC as ' + service} at {args.speed}x"
          f"{', looping' if args.loop else ''}. Ctrl+C to stop.")
    try:
        n = replay(records, target, speed=args.speed, max_gap=args.max_gap, loop=args.loop, seconds=args.seconds,
                   echo=print)
    except KeyboardInterrupt:
        n = -1
    finally:
        target.close()
    if n >= 0:
        print(f"Done: {n} records sent.")
    return 0

