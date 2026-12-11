---
id: KB-0210
title: "OAuth client credentials rejected (invalid_client)"
category: "Authentication / authorization"
apps: []
signatures: ["invalid_client", "Client authentication failed"]
tags: ["oauth", "client-credentials", "secret-rotation"]
---
## Symptoms
Service-to-service token requests fail with `invalid_client` or `Client authentication failed` and the calling service gets 401 from its dependencies.

## Cause
The client secret was rotated at the identity provider but not in the calling service's secret store, or the client was disabled.

## Diagnostic steps
1. Check when the client secret was last rotated at the identity provider.
2. Check the secret version mounted in the calling service (metadata only, never the value).

## Resolution steps
1. [change] Update the client secret in the secret store through the secrets change process and restart the service.

## Verification
Token requests succeed and 401s stop.
