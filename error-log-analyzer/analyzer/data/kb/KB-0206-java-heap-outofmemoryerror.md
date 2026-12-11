---
id: KB-0206
title: "Java heap OutOfMemoryError"
category: "Resource"
apps: ["payments-api"]
signatures: ["java.lang.OutOfMemoryError: Java heap space", "OutOfMemoryError", "GC overhead limit exceeded", "Pause Full (G1 Compaction Pause)"]
tags: ["jvm", "memory", "heap", "oom"]
updated: 2026-08-28
---
## Symptoms
A Java service logs `java.lang.OutOfMemoryError: Java heap space` or `GC overhead limit exceeded`. In payments-api, requests fail with `Handler dispatch failed: java.lang.OutOfMemoryError: Java heap space` (HTTP 500), and callers see 500, then connection refused while the service restarts. Leading signs come minutes earlier: heap after GC climbing in the `JVM heap after GC` lines, and G1 `Pause Full (G1 Compaction Pause)` collections that take seconds and free little. The pod often restarts with OOMKilled (exit code 137, see KB-0263) because the JVM's total memory passes the container limit before or after the heap is exhausted.

## Cause
The heap is too small for the workload, or objects leak: caches without a size limit or TTL (for example an in-memory idempotency or rate cache), or large result sets loaded into memory.

## Diagnostic steps
1. Check heap usage after GC over the last hours for a rising trend, and whether it resets at every restart.
2. Check cache statistics lines (entries, approximate size, evictions, maximum entries) for a cache that only grows.
3. Check whether a release, a large batch or a large query ran when the trend started.
4. Collect a heap histogram or the heap dump written on OOM (read-only analysis).

## Resolution steps
1. [change] If a release introduced the growth, roll it back with RB-007.
2. [change] Increase the heap and container memory limit through a reviewed config change as a short-term fix.
3. Raise a defect with the heap analysis for the owning team to fix the leak or the unbounded query.

## Verification
No OOM errors, no new restarts, and heap after GC stays flat.
