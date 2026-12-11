---
id: KB-0260
title: "JVM GC pauses over threshold"
category: "Resource"
apps: ["payments-api"]
signatures: ["GC pause of", "exceeded threshold of 500ms"]
tags: ["jvm", "gc", "g1", "latency"]
---
## Symptoms
payments-api logs `GC pause of <n>ms exceeded threshold of 500ms (collector=G1 Young Generation)` a few times per hour; p99 latency shows short spikes.

## Cause
Young-generation collections occasionally take longer under allocation bursts. A few per hour are normal; frequent pauses point to a heap that is too small or a memory leak.

## Diagnostic steps
1. Count GC pause warnings per hour and compare with the baseline (fewer than 15 per hour).
2. Check heap usage after GC on the JVM dashboard for an upward trend.
3. Check whether the heap size or GC settings changed in the last release.

## Resolution steps
1. No action at normal rates.
2. [change] If the heap was reduced in a release, restore it through the standard config change.
3. If heap after GC keeps rising, capture a heap histogram (read-only) and raise a defect for the owning team.

## Verification
GC pause warnings back to the baseline rate.
