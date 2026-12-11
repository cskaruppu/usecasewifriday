---
id: KB-0206
title: "Java heap OutOfMemoryError"
category: "Resource"
apps: []
signatures: ["java.lang.OutOfMemoryError: Java heap space", "OutOfMemoryError", "GC overhead limit exceeded"]
tags: ["jvm", "memory", "heap", "oom"]
---
## Symptoms
A Java service logs `java.lang.OutOfMemoryError: Java heap space` or `GC overhead limit exceeded`; the pod may restart with OOMKilled.

## Cause
The heap is too small for the workload or objects leak (caches without limits, large result sets loaded into memory).

## Diagnostic steps
1. Check heap usage after GC over the last hours for a rising trend.
2. Check whether a large batch or query ran when the error occurred.
3. Collect a heap histogram or the heap dump written on OOM (read-only analysis).

## Resolution steps
1. [change] Increase the heap and container memory limit through a reviewed config change as a short-term fix.
2. Raise a defect with the heap analysis for the owning team to fix the leak or the unbounded query.

## Verification
No OOM errors and heap after GC stays flat.
