---
id: RB-015
title: "auth-gateway rollback runbook"
category: "Configuration"
apps: ["auth-gateway"]
signatures: []
tags: ["rollback", "runbook", "release", "gitops", "change", "identity"]
---
## Symptoms
An auth-gateway release or configuration change is followed by login or authorization failures.

## Cause
Rolling back restores the previous gateway image and route/auth configuration.

## Diagnostic steps
1. Confirm the errors started after the new version first appeared in the gateway logs.
2. Find the previous image tag and configuration revision in the GitOps repository.
3. Check with the Identity team whether an identity-provider change happened at the same time.

## Resolution steps
1. [change] Raise an emergency change and get approval from the Identity team on-call lead.
2. [change] Revert the release commit in the GitOps repository and let the pipeline sync.
3. Watch login success rate and the 401/5xx rate for 15 minutes, then close the change.

## Verification
Login success and 401 rates are at baseline and the gateway logs the previous version.
