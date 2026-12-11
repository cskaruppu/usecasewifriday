---
id: KB-0208
title: "Database connection limit reached"
category: "Database"
apps: []
signatures: ["Too many connections", "sorry, too many clients already", "remaining connection slots are reserved"]
tags: ["database", "connections", "max-connections"]
---
## Symptoms
New connections fail with `Too many connections` (MySQL), `FATAL: sorry, too many clients already` or `remaining connection slots are reserved` (PostgreSQL).

## Cause
The sum of all clients' pool sizes exceeds the server's `max_connections`, often after scaling out pods or a failover that left old connections open.

## Diagnostic steps
1. Count connections per client user and host on the database (read-only).
2. Multiply pod replicas by each pool's maximum size and compare with `max_connections`.
3. Check for idle connections left by a failover.

## Resolution steps
1. [change] Lower client pool sizes or replicas through a reviewed config change.
2. [change] Increase `max_connections` through the DBA change process if the server has capacity.

## Verification
Connection count below 80% of `max_connections` and no connection errors.
