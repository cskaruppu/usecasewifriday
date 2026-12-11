---
id: KB-0209
title: "Oracle listener and TNS errors"
category: "Database"
apps: []
signatures: ["ORA-12541", "ORA-12514", "TNS:no listener"]
tags: ["database", "oracle", "tns", "listener"]
---
## Symptoms
Connections to an Oracle database fail with `ORA-12541: TNS:no listener` or `ORA-12514: TNS:listener does not currently know of service requested`.

## Cause
The listener is down, the service name is not registered (database restarting or failed over), or the connection string points to the wrong host or service.

## Diagnostic steps
1. Check the listener status with the DBA team.
2. Compare the connection string with the current service name and host after any failover.

## Resolution steps
1. [change] The DBA team restarts the listener or re-registers the service through their change process.
2. [change] Correct the connection string through the standard config change.

## Verification
Connections succeed and the errors stop.
