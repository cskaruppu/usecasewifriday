---
id: KB-0264
title: "Node.js process aborts with JavaScript heap out of memory"
category: "Resource"
apps: ["auth-gateway"]
signatures: ["Reached heap limit Allocation failed - JavaScript heap out of memory", "JavaScript heap out of memory", "heap usage above 85% of limit"]
tags: ["nodejs", "v8", "heap", "memory", "oom", "gateway"]
updated: 2026-10-21
---
## Symptoms
auth-gateway writes `FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory` to stderr. Before it comes a `<--- Last few GCs --->` block with back-to-back `Mark-Compact (reduce)` collections that free almost nothing, and the process exits with code 134 (SIGABRT). In the minutes before the crash, `heap usage above 85% of limit` warnings show heap_used_mb close to heap_limit_mb while `session_cache_entries` keeps growing. The ingress returns 502 (`connect() failed (111: Connection refused) while connecting to upstream`) until the gateway listens again. If the heap limit is close to the container limit, the kernel may kill the container first (OOMKilled, exit code 137, see KB-0263).

## Cause
V8 cannot grow the old generation beyond `--max-old-space-size`. When live objects keep growing, garbage collection frees less each time until an allocation fails and Node.js aborts. The usual source is an in-process cache with no TTL and no maximum size (sessions, JWKS clients, rate-limit buckets keyed by user or IP). A restart empties the cache, so under steady traffic the crash comes back every few minutes.

## Diagnostic steps
1. Plot `heap_used_mb` and `session_cache_entries` from the `process memory` lines since the last restart. A straight climb to the limit points to a leak; a plateau near the limit points to a heap that is too small.
2. Read the `<--- Last few GCs --->` block: `Mark-Compact (reduce)` collections that free less than 1 MB confirm the heap is full of live objects.
3. Check what changed: a gateway release, a client release that stopped reusing sessions, or a change to the cache TTL or `--max-old-space-size`.
4. Take a heap snapshot from a staging replica that replays the same traffic (read-only analysis). Do not attach an inspector in production.

## Resolution steps
1. [change] Give the in-process cache a maximum size and a TTL (for example 50,000 sessions and 30 minutes) through a reviewed config change, or roll back the release that removed them.
2. [change] As a short-term mitigation, add replicas through the GitOps change process so each instance takes less traffic and the restarts do not overlap.
3. [change] Keep `--max-old-space-size` at about 75 % of the container memory limit, so V8 fails with a clear message before the kernel OOM-kills the container.
4. Raise a defect for the gateway team with the heap snapshot findings.

## Verification
No FATAL heap errors and no restarts for 1 hour, heap_used_mb levels off below 70 % of heap_limit_mb, and ingress 502s are back at baseline.
