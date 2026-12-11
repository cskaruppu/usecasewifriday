---
id: KB-0263
title: "Kubernetes container OOMKilled (exit code 137) and memory limits"
category: "Resource"
apps: ["payments-api", "order-service", "auth-gateway"]
signatures: ["OOMKilled", "exit code 137"]
tags: ["kubernetes", "oom", "memory", "container", "restart", "limits"]
updated: 2026-10-27
---
## Symptoms
Kubernetes events show `Container <name> in pod <pod> was OOMKilled (exit code 137), restartCount=<n>`. The pod keeps its name and only the restart count goes up. The application log stops without a shutdown message and then shows a fresh startup (`Starting PaymentsApplication`, gunicorn `Listening at`, `auth-gateway starting`). While the container restarts, callers log `Connection refused`, `ECONNREFUSED`, 502 or 503, and after a few crashes the kubelet logs `Back-off restarting failed container` (CrashLoopBackOff).

## Cause
The memory used by everything in the container (JVM heap plus metaspace and thread stacks, the Node.js heap plus buffers, or all gunicorn workers together) went past the container's `resources.limits.memory`. The kernel's cgroup OOM killer stops the container with SIGKILL (137 = 128 + 9) and Kubernetes restarts it in the same pod, waiting longer each time (10 s, 20 s, 40 s and so on, up to 5 minutes). The usual reasons are a leak or an unbounded cache in the application, a runtime heap limit set too close to the container limit (or above it), or a memory limit lowered in a release.

## Diagnostic steps
1. Confirm the reason with `kubectl describe pod <pod> -n <namespace>`: `Last State: Terminated, Reason: OOMKilled, Exit Code: 137`. Exit code 134 with reason `Error` means the runtime aborted itself (for example at the Node.js heap limit), not the kernel.
2. Compare memory use before each kill with the limit (`kubectl top pod -n <namespace>` and the container working-set panel). A sawtooth that climbs to the limit and drops at every restart points to a leak.
3. Compare the runtime limit with the container limit: JVM `-Xmx` or `MaxRAMPercentage`, Node.js `--max-old-space-size`, or the number of gunicorn workers times the per-worker limit. Leave about 25 % of the container limit for memory outside the heap.
4. Check whether the restarts began with a release (the first log line of the new version) or with a change to `resources.limits.memory`.
5. Read the application's own warnings just before each kill (heap after GC, GC overhead, worker rss, process memory) to see which part grows.

## Resolution steps
1. [change] If a release introduced the growth, roll it back with the application's rollback runbook (RB-007, RB-012 or RB-015).
2. [change] As a short-term mitigation, raise `resources.limits.memory` and the runtime heap limit together through a reviewed GitOps change. Never edit the live deployment.
3. [change] Fix the cause in the next release: give the cache a maximum size and a TTL, or release the objects that leak.
4. Follow RB-020 to keep the service available while the fix is prepared.

## Verification
`restartCount` stops rising for 1 hour, no new OOMKilled events appear, the memory working set stays flat below 75 % of the limit, and callers' connection-refused errors stop.
