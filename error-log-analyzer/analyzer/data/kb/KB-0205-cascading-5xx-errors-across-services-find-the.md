---
id: KB-0205
title: "Cascading 5xx errors across services: find the origin"
category: "Dependency / third-party API"
apps: ["auth-gateway", "order-service"]
signatures: ["upstream order-service returned", "Payment call failed:"]
tags: ["cascade", "tracing", "502", "503", "dependency"]
---
## Symptoms
Several services report errors at the same time: the gateway logs `upstream order-service returned 502`, order-service logs `Payment call failed: 503 Service Unavailable`, and the deepest service logs its own error.

## Cause
One service in the request chain (client -> auth-gateway -> order-service -> payments-api) fails and every caller reports it in its own words. The callers are symptoms, not the cause.

## Diagnostic steps
1. Take a few trace ids from the gateway errors and find the same trace ids in order-service and payments-api.
2. The deepest service with an error on those traces is the origin; analyse that cluster.
3. Check whether the origin service had a release or configuration change just before.

## Resolution steps
1. Fix the origin service using its own KB article or runbook; no change is needed on the callers.
2. [change] If callers retry aggressively and amplify the load, lower their retry count through a standard config change.

## Verification
Errors stop in all services once the origin is fixed.
