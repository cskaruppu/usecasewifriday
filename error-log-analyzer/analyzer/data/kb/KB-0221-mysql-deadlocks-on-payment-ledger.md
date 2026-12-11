---
id: KB-0221
title: "MySQL deadlocks on payment_ledger"
category: "Database"
apps: ["payments-api"]
signatures: ["Deadlock found when trying to get lock", "SQL Error: 1213, SQLState: 40001", "MySQLTransactionRollbackException"]
tags: ["database", "mysql", "deadlock", "settlement", "payments"]
---
## Symptoms
payments-api logs `SQL Error: 1213, SQLState: 40001` and `Deadlock found when trying to get lock; try restarting transaction (table=payment_ledger)` with a `CannotAcquireLockException` stack. Most captures succeed after `Retrying transaction ... after deadlock`, but some fail with 500 and the gateway reports 502.

## Cause
Two transactions update the same `payment_ledger` rows in a different order. The usual pair is the settlement batch (`Settlement batch ... started for payment_ledger`) running with SERIALIZABLE isolation and online captures. MySQL rolls one of them back as the deadlock victim.

## Diagnostic steps
1. Check whether a settlement batch was running when the deadlocks started (look for `Settlement batch` lines in the same window).
2. Run `SHOW ENGINE INNODB STATUS` on a read-only session and read the LATEST DETECTED DEADLOCK section.
3. Count deadlocks per minute and the share of captures that failed after 3 attempts.
4. Check the isolation level and batch size configured for the settlement job.

## Resolution steps
1. [change] Reschedule the settlement batch outside peak checkout hours through the job scheduler change process.
2. [change] Reduce the settlement batch size or switch it to READ COMMITTED isolation through a reviewed release.
3. [change] Make both code paths lock ledger rows in the same order (by ledger id) in the next release.
4. Keep the retry policy (3 attempts) in place; it turns most deadlocks into retries instead of failures.

## Verification
Deadlocks drop to fewer than one per hour and no capture fails after 3 attempts during the next settlement run.
