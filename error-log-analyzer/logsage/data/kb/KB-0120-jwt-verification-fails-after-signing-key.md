---
id: KB-0120
title: "JWT verification fails after signing-key rotation (kid not found in JWKS)"
category: "Authentication / authorization"
apps: ["auth-gateway"]
signatures: ["not found in JWKS", "JWT signature verification failed"]
tags: ["jwt", "jwks", "key-rotation", "identity-provider", "401"]
---
## Symptoms
auth-gateway rejects a share of requests with 401 and logs `JWT signature verification failed: kid <id> not found in JWKS`. Only tokens issued after a point in time fail; older tokens still work. Users report being logged out right after signing in.

## Cause
The identity provider rotated its signing key and issues tokens with a new `kid`. auth-gateway caches the JWKS for 24 hours (`ttl_s=86400`) and does not refresh on an unknown kid, so it cannot find the new key until the cache expires.

## Diagnostic steps
1. Read the failing kid from the error and compare it with the keys published at https://idp.example.org/.well-known/jwks.json.
2. Check the `JWKS refresh skipped, cache still fresh` lines for the cache age and TTL.
3. Confirm with the Identity team when the key rotation happened.

## Resolution steps
1. [change] Restart auth-gateway pods through the standard change process (or call the JWKS refresh admin endpoint) so the cache reloads.
2. [change] Set the JWKS cache to refresh on an unknown kid (at most once per minute) in the next release.
3. Ask the Identity team to publish new keys at least 24 hours before they start signing with them.

## Verification
No `not found in JWKS` errors for 15 minutes and the 401 rate is back to baseline (expired tokens only).
