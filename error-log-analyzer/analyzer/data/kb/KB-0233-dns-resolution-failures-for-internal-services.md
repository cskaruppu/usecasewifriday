---
id: KB-0233
title: "DNS resolution failures for internal services"
category: "Network / timeout"
apps: ["order-service"]
signatures: ["Temporary failure in name resolution", "socket.gaierror", "NameResolutionError"]
tags: ["dns", "network", "coredns", "inventory-service"]
---
## Symptoms
order-service logs `Inventory check failed: [Errno -3] Temporary failure in name resolution (host=inventory-service)` with a chained traceback (`socket.gaierror` then `requests.exceptions.ConnectionError`), checkouts fail with 503, and `DNS lookup for inventory-service took ...ms (resolver=..., result=SERVFAIL)` warnings appear.

## Cause
Cluster DNS cannot resolve the service name. Causes seen before: CoreDNS pods overloaded or restarting, a service renamed or moved to another namespace, or an upstream resolver outage.

## Diagnostic steps
1. Resolve `inventory-service` from a debug pod in the same namespace (read-only `nslookup`).
2. Check CoreDNS pod health, restarts and request latency.
3. Check whether inventory-service was renamed or moved in a recent change.

## Resolution steps
1. [change] Scale CoreDNS or restart unhealthy CoreDNS pods through the platform change process.
2. [change] If the service moved, update the order-service setting to the fully qualified name through a standard config change.
3. Ask the platform team to check the upstream resolver if CoreDNS is healthy.

## Verification
Name resolution succeeds, no `Temporary failure in name resolution` errors for 15 minutes, and checkouts succeed.
