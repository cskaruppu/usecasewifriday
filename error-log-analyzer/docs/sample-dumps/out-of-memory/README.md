# Out-of-memory sample logs

Synthetic demo data: three fictional applications, generated names, `example.com`/`example.org` emails and documentation-range IP addresses. One 90-minute window (2026-12-10 15:15 to 16:45 UTC) with three out-of-memory failures one after the other. The same files are in `analyzer/data/sample_logs/out-of-memory/`.

Generated from the `analyzer` folder with a fixed seed, so the command gives the same bytes again:

```powershell
python -m error_log_analyzer.demo.generator batch --minutes 90 --end 2026-12-10T16:45:00Z --out data/sample_logs/out-of-memory --scenarios node-heap-oom@6,memory-pressure@32,jvm-heap-oom@58 --duration-minutes 24 --seed 7 --rate 1.5
```

| File | Format | What it shows |
| --- | --- | --- |
| `auth-gateway.log` | logfmt | **node-heap-oom**, 15:21 to 15:45. The session cache grows (`process memory` lines, then `heap usage above 85% of limit`) until V8 aborts with `FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory` and a `<--- Last few GCs --->` report (exit code 134). Some crashes are `OOMKilled (exit code 137)` instead. The container restarts in the same pod (restartCount 1 to 5) with a growing back-off (`Back-off restarting failed container`), and the ingress logs 502 `connect() failed (111: Connection refused)` while it is down. Later it shows the callers' side of the other two failures. |
| `order-service.log` | text with Python tracebacks | **memory-pressure**, 15:47 to 16:11. The export cache grows, workers pass 512 MB and are recycled, exports fail with `MemoryError`, and three times the whole container passes its 2Gi limit: `Container order-service in pod ... was OOMKilled (exit code 137), restartCount=1..3`, followed by a fresh gunicorn startup. From 16:13 it logs `Payment call failed: 500` and `[Errno 111] Connection refused (host=payments-api)` for the payments-api failure. |
| `payments-api.log` | JSON (Logback) | **jvm-heap-oom**. Release 2.3.2 rolls out at 16:13 with an unbounded idempotency cache (`max_entries=unbounded`). Heap after GC climbs, G1 `Pause Full` collections take seconds, `GC overhead limit exceeded` warnings and liveness probe failures follow, then requests fail with `java.lang.OutOfMemoryError: Java heap space` (500). The container is OOMKilled three times (16:20, 16:28, 16:36, restartCount 1 to 3) and Spring Boot starts again each time; 2.3.0 is rolled back at 16:37. |

Kubernetes events are written into each application's file by the `kubernetes.events` logger, with `pod`, `namespace`, `container` and `node` fields, so the analyzer's Kubernetes panel can show the pod, its restarts and the OOMKilled events.

## What the analyzer finds

Upload the three files together (or replay them), then open each cluster:

| Cluster | Category, confidence | Best KB match | Past incident |
| --- | --- | --- | --- |
| payments-api `Handler dispatch failed: java.lang.OutOfMemoryError: Java heap space` | Resource, high | KB-0206 | INC-10248, INC-10104 |
| auth-gateway `FATAL ERROR: Reached heap limit ... JavaScript heap out of memory` | Resource, high | KB-0264 | INC-10316 |
| order-service `Unhandled MemoryError in ...` | Resource, high | KB-0262 | |
| `Container ... was OOMKilled (exit code 137)`, all three services | Resource, high | KB-0263, runbook RB-020 | INC-10194 |

To watch the same failures live, inject `jvm-heap-oom`, `node-heap-oom` or `memory-pressure` from the dashboard sidebar (Demo scenarios) or the generator's control API (`POST http://127.0.0.1:8765/inject`).
