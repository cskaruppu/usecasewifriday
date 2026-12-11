---
id: KB-0201
title: "Connection refused to a downstream service"
category: "Network / timeout"
apps: []
signatures: ["Connection refused", "ECONNREFUSED", "Communications link failure"]
tags: ["network", "connection-refused", "dependency"]
---
## Symptoms
Calls to a dependency fail immediately with `Connection refused` (Java), `ECONNREFUSED` (Node.js) or `[Errno 111] Connection refused` (Python).

## Cause
Nothing listens on the target host and port: the dependency is down or restarting, the port or host name in the configuration is wrong, or a network policy rejects the connection.

## Diagnostic steps
1. Check the health and recent restarts of the target service.
2. Compare the host and port in the error with the service's configured address.
3. Check recent network policy or service changes for the namespace.

## Resolution steps
1. [change] Restart or scale the dependency through its owner's change process if it is down.
2. [change] Correct a wrong address through the standard config change.

## Verification
Calls succeed and no `Connection refused` errors for 15 minutes.
