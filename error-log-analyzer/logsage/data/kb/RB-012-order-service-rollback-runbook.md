---
id: RB-012
title: "order-service rollback runbook"
category: "Configuration"
apps: ["order-service"]
signatures: ["KeyError: 'PAYMENTS_BASE_URL'"]
tags: ["rollback", "runbook", "release", "gitops", "change", "orders"]
---
## Symptoms
An order-service release is followed by new errors (for example a missing setting), and the forward fix is not immediate.

## Cause
Rolling back restores the last known good image and settings overlay.

## Diagnostic steps
1. Confirm the first error came after the first log line of the new version.
2. Find the previous image tag and settings revision in the GitOps repository.
3. Check for database migrations in the release; involve the Orders team DBA if any are not backward compatible.

## Resolution steps
1. [change] Raise an emergency change and get approval from the Orders team on-call lead.
2. [change] Revert the release commit in the GitOps repository and let the pipeline sync. Do not edit the cluster directly.
3. Watch the order-service error rate for 15 minutes, then close the change with the evidence.

## Verification
order-service logs the previous version, the new error template stops, and checkout success is at baseline.
