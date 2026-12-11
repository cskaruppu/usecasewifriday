---
id: KB-0150
title: "GitOps release and rollback guide"
category: "Configuration"
apps: []
signatures: []
tags: ["rollback", "release", "gitops", "argo-cd", "change"]
---
## Symptoms
A release or configuration change needs to be undone, or a team is unsure how to roll back safely for any service deployed through the GitOps pipeline.

## Cause
All application releases and configuration changes are declared in the GitOps repository. The cluster is reconciled from that repository, so manual edits are overwritten and are not auditable.

## Diagnostic steps
1. Identify the commit that introduced the change (image tag bump or config change) and its change id.
2. Check the sync status and history of the application in the GitOps tool.
3. Check whether the release included schema migrations, feature-flag changes or secrets that also need to be reverted.

## Resolution steps
1. [change] Under an approved change, revert the release commit in the GitOps repository and let the pipeline sync it.
2. [change] If a feature flag was changed together with the release, revert it through the flag service in the same change.
3. Record the rollback and the evidence in the change ticket.

## Verification
The application reports the previous version in its logs, the sync status is healthy, and the error rate is at baseline.
