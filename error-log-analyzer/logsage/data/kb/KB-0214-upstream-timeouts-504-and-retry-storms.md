---
id: KB-0214
title: "Upstream timeouts (504) and retry storms"
category: "Network / timeout"
apps: []
signatures: ["504 Gateway Timeout", "context deadline exceeded", "upstream request timeout"]
tags: ["timeout", "504", "retries"]
---
## Symptoms
Callers report `504 Gateway Timeout`, `context deadline exceeded` or `upstream request timeout`; latency is at the configured timeout.

## Cause
A dependency answers slower than the caller's timeout. Retries from several layers can multiply the load and make it worse.

## Diagnostic steps
1. Find the slowest hop with trace ids across services.
2. Compare each layer's timeout and retry count; inner timeouts should be shorter than outer ones.

## Resolution steps
1. Fix the slow dependency first (see its own article).
2. [change] Align timeouts and reduce retries through a standard config change.

## Verification
Latency below the timeouts and no 504s for 15 minutes.
