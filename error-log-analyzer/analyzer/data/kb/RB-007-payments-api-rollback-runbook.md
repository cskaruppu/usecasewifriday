---
id: RB-007
title: "payments-api rollback runbook"
category: "Configuration"
apps: ["payments-api"]
signatures: ["HikariPool-1 - Connection is not available", "maximumPoolSize=10"]
tags: ["rollback", "runbook", "release", "gitops", "change", "payments"]
---
## Symptoms
A payments-api release (new image tag or config revision) is followed by a rise in errors or latency, and the fix is not quick or not certain. Typical signals: a new error template that started after the `Started PaymentsApplication` line of the new version, or a config value that changed in the release.

## Cause
Rolling back restores the last known good image and configuration. It is the safest fix when a release introduced the problem and a forward fix needs more time than the error budget allows.

## Diagnostic steps
1. Confirm the release correlates with the errors: compare the rollout time (first log line with the new version) with the first occurrence of the new error.
2. Find the previous image tag and config revision in the GitOps repository history and in the deployment record (change id CHG00xxxxx).
3. Check that the release contains no database migration that is not backward compatible; if it does, involve the Payments Platform DBA before rolling back.
4. Check the payments-api error-rate and latency panels so you have a baseline to verify against.

## Resolution steps
1. [change] Raise an emergency change and get approval from the Payments Platform on-call lead.
2. [change] Re-deploy the previous image tag and config revision through the GitOps pipeline (revert the release commit). Do not edit the cluster directly.
3. Watch the error-rate panel for 15 minutes; if the errors stop, close the change with the evidence.
4. If the errors continue after the rollback, the release was not the cause: escalate to the Payments Platform on-call engineer and keep the change open.

## Verification
The pods run the previous version (log lines show the old `version`), the new error template stops within 5 minutes, and the error rate stays at baseline for 15 minutes.
