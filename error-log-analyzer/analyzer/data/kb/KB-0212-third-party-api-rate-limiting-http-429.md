---
id: KB-0212
title: "Third-party API rate limiting (HTTP 429)"
category: "Dependency / third-party API"
apps: []
signatures: ["429 Too Many Requests", "rate limit exceeded"]
tags: ["third-party", "rate-limit", "429"]
---
## Symptoms
Calls to an external API fail with `429 Too Many Requests` or `rate limit exceeded`.

## Cause
We exceed the provider's quota: traffic peak, retry storm, or a shared API key.

## Diagnostic steps
1. Check the provider's quota headers or dashboard for limit and reset time.
2. Check retry settings and whether retries multiply the load.
3. Check for other callers sharing the key.

## Resolution steps
1. Ask the provider for a temporary quota increase.
2. [change] Add client-side rate limiting and exponential back-off through a standard config change.

## Verification
No 429 errors beyond occasional single retries.
