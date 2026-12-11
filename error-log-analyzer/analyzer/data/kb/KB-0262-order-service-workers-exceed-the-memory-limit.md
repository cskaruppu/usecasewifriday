---
id: KB-0262
title: "order-service workers exceed the memory limit (MemoryError)"
category: "Resource"
apps: ["order-service"]
signatures: ["exceeded memory limit", "Unhandled MemoryError in", "upstream order-service connection reset (ECONNRESET)"]
tags: ["memory", "gunicorn", "worker", "cache", "orders"]
updated: 2026-09-10
---
## Symptoms
order-service logs `Worker <pid> exceeded memory limit (rss=<n>MB, limit=512MB), restarting` repeatedly, exports fail with `Unhandled MemoryError in GET /api/orders/export` and a traceback ending in `MemoryError`, and the gateway logs `upstream order-service connection reset (ECONNRESET)` for requests in flight on a recycled worker. Worker memory lines show rss close to 512 MB and the export cache keeps growing. When all four workers are near the limit at once, the container passes its 2Gi memory limit and Kubernetes kills it (`Container order-service in pod <pod> was OOMKilled (exit code 137)`, see KB-0263); the gateway then logs `upstream order-service connection refused (ECONNREFUSED)` until gunicorn is listening again.

## Cause
The order export cache has no size limit, so large customers' exports accumulate in worker memory until the worker hits the 512 MB limit and is recycled.

## Diagnostic steps
1. Check the `Worker ... memory rss=` and `Order export cache: entries=` lines for growth over time.
2. Count worker restarts per hour and correlate them with export requests; check the pod's restartCount for container restarts.
3. Check the export cache settings (TTL, maximum entries) in the current configuration.

## Resolution steps
1. [change] Set a maximum size for the export cache (e.g. 200 entries) through the standard config change.
2. [change] Restart order-service workers through the change process to release memory as a short-term fix.
3. [change] Move large exports to the asynchronous export job in the next release.

## Verification
No worker restarts for 1 hour, rss stays below 350 MB, and exports succeed.
