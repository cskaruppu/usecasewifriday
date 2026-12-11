---
id: KB-0231
title: "fraud-check read timeouts"
category: "Network / timeout"
apps: ["payments-api"]
signatures: ["Read timed out calling fraud-check", "SocketTimeoutException: Read timed out"]
tags: ["timeout", "fraud-check", "network", "fallback", "payments"]
---
## Symptoms
payments-api logs `Read timed out calling fraud-check at 198.51.100.23:8443 after 5000ms`. A few warnings per hour with `(fallback=rules-only)` are expected and harmless: the payment continues with the rules-only score. An ERROR without fallback, with a `ResourceAccessException` / `SocketTimeoutException` stack, means the checkout failed with 504; order-service then logs `Payment call failed: 504 Gateway Timeout`.

## Cause
The fraud-check service answers slower than the 5 second read timeout. Causes seen before: fraud-check maintenance or a slow model deployment, network packet loss to 198.51.100.0/24, or the fallback being disabled by a feature flag so every timeout fails the checkout.

## Diagnostic steps
1. Check the fraud-check latency metric and the `fraud-check latency p99=` lines for the window.
2. Count timeouts per minute and split them into WARN (fallback used) and ERROR (checkout failed).
3. Check the fraud-check status page and change calendar for maintenance.
4. Check whether the `fraud-fallback` feature flag is enabled in the current configuration.

## Resolution steps
1. Ask the fraud-check team (Risk Engineering) to confirm the incident on their side and share an ETA.
2. [change] Enable the rules-only fallback flag through the feature-flag change process so checkouts continue while fraud-check is slow.
3. [change] Do not raise the read timeout above 5 s without Risk approval; if approved, change it through the standard config change.

## Verification
Timeouts are back to fewer than 5 warnings per hour, no ERROR lines for 15 minutes, and checkout success rate is at baseline.
