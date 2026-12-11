---
id: RB-020
title: "Out-of-memory crash loop runbook (OOMKilled restarts)"
category: "Resource"
apps: ["payments-api", "order-service", "auth-gateway"]
signatures: ["OOMKilled", "restartCount="]
tags: ["runbook", "oom", "memory", "kubernetes", "restart", "crashloop"]
updated: 2026-11-04
---
## Symptoms
A service restarts again and again because it runs out of memory. Kubernetes events show `was OOMKilled (exit code 137), restartCount=<n>` with n rising, or the runtime aborts shortly before each restart (`java.lang.OutOfMemoryError`, `JavaScript heap out of memory`, `MemoryError`). Callers see connection refused, 502 or 503 at every restart.

## Cause
Each restart frees the memory, so the service works for a few minutes and then fails again. When several replicas crash at different times, the error rate stays high and the back-off between restarts keeps growing.

## Diagnostic steps
1. List the pods and their restart counts with `kubectl get pods -n <namespace> -l app=<service>`, and note which pods restart and how often.
2. Read the last lines before each restart with `kubectl logs <pod> -n <namespace> --previous` to see which memory warning came first.
3. Compare the start of the restarts with the last release and with traffic. A release points to a code or config change; a traffic peak points to capacity.
4. Check whether a heap dump or heap snapshot was written (JVM `-XX:+HeapDumpOnOutOfMemoryError` path, Node.js `--heapsnapshot-near-heap-limit`) and copy it off the pod before it is lost.

## Resolution steps
1. [change] Open an emergency change and tell the service's on-call lead and the incident channel.
2. [change] If the restarts began with a release, roll it back with the service's rollback runbook (RB-007 for payments-api, RB-012 for order-service, RB-015 for auth-gateway).
3. [change] If no release is involved, raise the container memory limit and the runtime heap limit together by one step (for example 2Gi to 3Gi) and add a replica, through the GitOps pipeline only.
4. Once the service is stable, give the heap dump to the owning team and track the leak fix in a problem record.

## Verification
restartCount stays the same on every pod for 30 minutes, no new OOMKilled events appear, and the callers' error rate is back at baseline.
