---
id: KB-0207
title: "File permission denied"
category: "Configuration"
apps: []
signatures: ["Permission denied", "EACCES: permission denied", "PermissionError: [Errno 13]"]
tags: ["filesystem", "permissions", "container"]
---
## Symptoms
A service fails to read or write a file with `Permission denied`, `EACCES` (Node.js) or `PermissionError: [Errno 13]` (Python).

## Cause
The container runs as a different user than the owner of the mounted volume or file, often after a base image or securityContext change.

## Diagnostic steps
1. Check the user id the container runs as and the owner and mode of the path in the error (read-only).
2. Check recent base image or securityContext changes.

## Resolution steps
1. [change] Set fsGroup or fix the volume ownership through a reviewed deployment change.
2. Never run the container as root to work around it.

## Verification
The service reads and writes the path without errors.
