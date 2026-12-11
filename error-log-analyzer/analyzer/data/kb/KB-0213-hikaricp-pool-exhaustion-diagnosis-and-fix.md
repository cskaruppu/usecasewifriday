---
id: KB-0213
title: "HikariCP pool exhaustion: diagnosis and fix"
category: "Resource"
apps: ["payments-api"]
signatures: ["Connection is not available, request timed out after", "HikariPool-1 - Pool stats (total=10, active=10, idle=0", "SQLTransientConnectionException"]
tags: ["database", "connection-pool", "hikaricp", "release", "payments"]
---
## Symptoms
payments-api logs `HikariPool-1 - Connection is not available, request timed out after 30000ms` with a `java.sql.SQLTransientConnectionException` stack trace. Pool stats show every connection active and a growing number of waiting threads, for example `Pool stats (total=10, active=10, idle=0, waiting=37)`. Callers see the failure as 503 from payments-api, `Payment call failed: 503 Service Unavailable` in order-service and `upstream order-service returned 502` at auth-gateway, all on the same trace ids. Request latency jumps to about 30 seconds (the connection timeout).

## Cause
The HikariCP pool has fewer connections than concurrent requests need, so threads wait for a connection until `connectionTimeout` (30 s) expires. The most common trigger is a configuration change that lowers `spring.datasource.hikari.maximum-pool-size` (for example from 50 to 10 in a release). Less often, slow queries or a leaked connection hold connections longer than usual so the same pool size is no longer enough.

## Diagnostic steps
1. Check active, idle and waiting connections on the payments-api DB pool dashboard, or the latest `HikariPool-1 - Pool stats` lines.
2. Read the `HikariPool-1 - configuration: maximumPoolSize=...` line logged at startup and compare it with the value before the last release (50 in the 2.3.0 baseline).
3. Compare `spring.datasource.hikari.maximum-pool-size` between the current and previous config revisions (the `Located environment ... version=<rev>` startup line names the revision).
4. Check the database for long-running queries and lock waits in the same window to rule out slow queries holding connections.
5. Confirm the error started after the rollout: compare the first error time with the `Started PaymentsApplication` line.

## Resolution steps
1. [change] Restore `maximum-pool-size` to 50 through the standard change process (config change in the GitOps repository, reviewed and approved).
2. [change] If errors continue 15 minutes after the change, roll back payments-api to the previous version using RB-007.
3. [change] If slow queries hold connections, add the missing index or fix the query through the normal release process (see KB-0204).
4. Raise a problem ticket so the pool size is covered by the release checklist and a config regression test.

## Verification
No new `Connection is not available` errors for 15 minutes, pool stats show `waiting=0`, and the payments-api error rate and p95 latency are back to baseline (under 5 errors per minute, p95 under 300 ms).
