---
id: KB-0130
title: "Expired certificate on the identity provider"
category: "Configuration"
apps: ["auth-gateway"]
signatures: ["certificate has expired (CERT_HAS_EXPIRED)", "CERT_HAS_EXPIRED"]
tags: ["tls", "certificate", "identity-provider", "login"]
---
## Symptoms
Every login fails with 502 and auth-gateway logs `unable to verify upstream identity-provider: certificate has expired (CERT_HAS_EXPIRED)`; the identity-provider health check fails with the same reason.

## Cause
The TLS certificate presented by the identity provider (idp.example.org) expired, or an intermediate in its chain did, so auth-gateway refuses the connection.

## Diagnostic steps
1. Check the certificate validity of idp.example.org from a debug pod (read-only `openssl s_client`).
2. Confirm with the Identity team whether the certificate renewal job ran.
3. Check whether auth-gateway pins an old intermediate in its trust bundle.

## Resolution steps
1. [change] The Identity team renews and deploys the identity-provider certificate through their change process.
2. [change] If the trust bundle in auth-gateway is outdated, update it through a standard config change.
3. Add certificate-expiry monitoring with alerts 30 and 7 days before expiry. Do not disable TLS verification.

## Verification
Logins succeed and no `CERT_HAS_EXPIRED` errors appear for 15 minutes.
