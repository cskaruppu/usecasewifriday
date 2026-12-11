---
id: KB-0172
title: "Missing required setting after release (KeyError)"
category: "Configuration"
apps: ["order-service"]
signatures: ["KeyError: 'PAYMENTS_BASE_URL'", "Unhandled KeyError in", "Warm-up of payments client failed"]
tags: ["configuration", "settings", "release", "keyerror", "orders"]
---
## Symptoms
Right after an order-service rollout every order that calls payments-api fails with 500. order-service logs `Unhandled KeyError in POST /api/orders: 'PAYMENTS_BASE_URL'` with a Python traceback ending in `KeyError: 'PAYMENTS_BASE_URL'`; the startup line reports one key fewer than before, e.g. `Loaded settings from /app/config/settings.yaml (keys=41)` instead of `keys=42`. The gateway logs `upstream order-service returned 500`.

## Cause
A required setting is missing from the release's settings file or environment. In past cases the key was renamed in code and in the dev overlay but not in the prod overlay of the GitOps repository.

## Diagnostic steps
1. Compare the `Loaded settings ... (keys=N)` startup line before and after the rollout.
2. Diff `settings.yaml` and the prod overlay between the previous and the current release.
3. Check which code path reads the key (the traceback names the file and line).

## Resolution steps
1. [change] Roll back order-service to the previous version with RB-012 if checkouts are failing.
2. [change] Add the missing key to the prod overlay through the standard config change, then redeploy.
3. Add a startup check that fails the readiness probe when required settings are missing.

## Verification
Startup reports the expected number of keys, no `KeyError` lines for 15 minutes, and checkout success rate is at baseline.
