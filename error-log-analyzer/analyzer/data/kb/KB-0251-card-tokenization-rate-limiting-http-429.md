---
id: KB-0251
title: "Card tokenization rate limiting (HTTP 429)"
category: "Dependency / third-party API"
apps: ["payments-api"]
signatures: ["Card tokenization service returned 429 Too Many Requests"]
tags: ["third-party", "rate-limit", "tokenization", "429", "payments"]
---
## Symptoms
payments-api logs `Card tokenization service returned 429 Too Many Requests, retrying in 250ms (attempt 1 of 3)`. Occasional single retries are normal. When the provider's quota is exhausted the client logs `... 429 Too Many Requests (retries exhausted)`, the checkout fails with 502 and quota lines show `remaining=0`.

## Cause
The third-party tokenization provider allows 50 calls per second for our merchant account. Traffic peaks (campaigns), retry storms or a second caller sharing the same API key push us over the limit.

## Diagnostic steps
1. Check the `Tokenization quota:` lines and the provider dashboard for the remaining quota and reset time.
2. Compare the checkout rate with the 50 calls per second limit; look for a campaign or batch job that started.
3. Check whether another service or environment uses the same tokenization API key.

## Resolution steps
1. Contact the tokenization provider's support to request a temporary quota increase (account manager on file).
2. [change] Enable client-side request smoothing (token bucket at 45/s) through the standard config change.
3. [change] If a non-production environment shares the key, rotate it to its own key through the secrets change process.

## Verification
No `(retries exhausted)` errors for 15 minutes and retries back to a few per hour.
