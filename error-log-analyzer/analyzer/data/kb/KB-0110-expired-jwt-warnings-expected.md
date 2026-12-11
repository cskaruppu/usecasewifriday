---
id: KB-0110
title: "Expired JWT warnings (expected)"
category: "Authentication / authorization"
apps: ["auth-gateway"]
signatures: ["JWT expired for user"]
tags: ["jwt", "expired-token", "expected", "401"]
---
## Symptoms
auth-gateway logs `JWT expired for user <email>` and returns 401 a few times per minute. Clients refresh the token and retry; users do not notice.

## Cause
Access tokens live 15 minutes. Clients that were idle send an expired token once, get 401 and refresh. This is expected behaviour.

## Diagnostic steps
1. Compare the rate of `JWT expired` warnings with the normal rate (about 1 per minute at normal traffic).
2. If the rate jumped, check the gateway clock against NTP and the token TTL configured at the identity provider.

## Resolution steps
1. No action at normal rates.
2. [change] If the clock drifted, the platform team fixes NTP on the affected nodes through the change process.
3. [change] If the token TTL was shortened by mistake, the Identity team restores it through their change process.

## Verification
The warning rate is back to about 1 per minute.
