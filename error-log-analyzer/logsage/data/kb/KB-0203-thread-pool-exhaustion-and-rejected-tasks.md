---
id: KB-0203
title: "Thread pool exhaustion and rejected tasks"
category: "Resource"
apps: []
signatures: ["RejectedExecutionException", "Thread pool is EXHAUSTED", "event loop lag"]
tags: ["threads", "executor", "saturation"]
---
## Symptoms
Requests queue up and fail with `RejectedExecutionException`, `Thread pool is EXHAUSTED`, or (Node.js) high event-loop lag and latency spikes.

## Cause
Work arrives faster than the pool can process it, usually because a dependency got slower and threads wait longer, or the pool was sized for lower traffic.

## Diagnostic steps
1. Check active threads, queue size and rejected-task counters on the service dashboard.
2. Check the latency of the dependencies the busy threads are waiting on.
3. Take a thread dump (read-only) to see where threads are blocked.

## Resolution steps
1. [change] Increase the pool size or queue capacity through a reviewed config change, within the limits of the downstream dependency.
2. Fix the slow dependency first if threads are waiting on it.

## Verification
No rejected tasks and queue depth back to baseline.
