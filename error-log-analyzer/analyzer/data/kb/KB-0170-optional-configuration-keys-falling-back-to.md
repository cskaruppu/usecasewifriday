---
id: KB-0170
title: "Optional configuration keys falling back to defaults"
category: "Configuration"
apps: ["order-service"]
signatures: ["not set, using default"]
tags: ["configuration", "defaults", "expected"]
---
## Symptoms
order-service logs `Optional config key '<KEY>' not set, using default <value>` at startup and when workers restart.

## Cause
Some settings are optional and have safe defaults. The warning is informational unless the default is wrong for production.

## Diagnostic steps
1. Check which key is reported and whether its default suits production (see the settings reference).
2. Compare with the previous release to see whether the key was removed by mistake.

## Resolution steps
1. No action if the default is intended.
2. [change] If the key should be set, add it to the prod overlay through the standard config change.

## Verification
The warning no longer appears for keys that should be set.
