---
id: KB-0204
title: "Slow SQL queries and missing indexes"
category: "Database"
apps: []
signatures: ["Query execution time exceeded", "canceling statement due to statement timeout", "slow query", "Lock wait timeout exceeded"]
tags: ["database", "slow-query", "index", "locks"]
---
## Symptoms
Queries exceed their time limit (`canceling statement due to statement timeout` in PostgreSQL, `Lock wait timeout exceeded` in MySQL) or slow-query warnings rise; connection pools fill because connections are held longer.

## Cause
A query plan changed (missing index, stale statistics, data growth) or locks are held by a long transaction or a migration.

## Diagnostic steps
1. Find the slowest statements in `pg_stat_statements` or the MySQL slow log (read-only).
2. Run EXPLAIN (without ANALYZE on production writes) for the slow statement.
3. Check for long-running transactions and lock waits in the same window.

## Resolution steps
1. [change] Add the missing index (online/concurrently) through the database change process.
2. [change] Update statistics through the DBA change process.
3. Ask the owning team to fix the query in their next release.

## Verification
Query time and slow-query rate back to baseline.
