---
id: KB-0270
title: "Log volume full (ENOSPC) on auth-gateway"
category: "Resource"
apps: ["auth-gateway"]
signatures: ["ENOSPC: no space left on device"]
tags: ["disk", "enospc", "log-rotation", "volume"]
---
## Symptoms
auth-gateway logs `ENOSPC: no space left on device, write '/var/log/auth-gateway/access.log'` for many requests and `log volume usage` shows `used_pct=100`. Requests still succeed, but access logs are lost.

## Cause
The access-log volume is full because log rotation stopped (logrotate sidecar crashed or its config changed) or the volume is too small for the current traffic.

## Diagnostic steps
1. Check `log volume usage` lines and the volume metric for when usage started to climb.
2. Check that the logrotate sidecar is running and when it last rotated the file.
3. Check the size of rotated files and the retention setting.

## Resolution steps
1. [change] Restart the logrotate sidecar or rotate the log manually through the standard change process.
2. [change] Increase the volume size or lower retention through a reviewed config change.
3. Add an alert at 80% volume usage.

## Verification
`used_pct` back below 70% and no `ENOSPC` errors for 15 minutes.
