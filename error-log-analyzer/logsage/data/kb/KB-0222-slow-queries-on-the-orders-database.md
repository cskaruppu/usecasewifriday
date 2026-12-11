---
id: KB-0222
title: "Slow queries on the orders database"
category: "Database"
apps: ["order-service"]
signatures: ["Slow query on orders took"]
tags: ["database", "postgres", "slow-query", "index"]
---
## Symptoms
order-service logs `Slow query on orders took <n>ms (threshold=1000ms)` and some order lookups are slow.

## Cause
Occasional slow queries come from cold caches or vacuum. A sustained rise usually means a missing or dropped index, table bloat or a plan change after statistics were updated.

## Diagnostic steps
1. Count slow-query warnings per hour and compare with the baseline (a few per hour).
2. Check `pg_stat_statements` (read-only) for the slowest statements on the orders table.
3. Check whether a migration changed indexes on the orders table.

## Resolution steps
1. No action at normal rates.
2. [change] Recreate the missing index concurrently through the database change process.
3. [change] Schedule VACUUM ANALYZE on the orders table through the DBA change process if bloat is high.

## Verification
Slow-query warnings back to a few per hour and order lookup p95 below 100 ms.
