---
id: KB-0202
title: "TLS/SSL handshake failures"
category: "Configuration"
apps: []
signatures: ["SSLHandshakeException", "PKIX path building failed", "CERTIFICATE_VERIFY_FAILED", "handshake failure"]
tags: ["tls", "certificate", "truststore"]
---
## Symptoms
Outbound HTTPS calls fail with `javax.net.ssl.SSLHandshakeException: PKIX path building failed` (Java), `SSL: CERTIFICATE_VERIFY_FAILED` (Python) or a handshake failure alert.

## Cause
The client does not trust the server's certificate chain (missing intermediate, new CA, outdated truststore) or the two sides share no TLS version or cipher.

## Diagnostic steps
1. Inspect the server's certificate chain from a debug pod (read-only `openssl s_client -showcerts`).
2. Compare it with the client's truststore or CA bundle.
3. Check whether the server changed its certificate or TLS policy recently.

## Resolution steps
1. [change] Update the client's truststore or CA bundle through the standard config change.
2. Ask the server owner to serve the full chain if an intermediate is missing. Never disable certificate verification.

## Verification
Handshakes succeed and the calls return normal responses.
