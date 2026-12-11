---
id: KB-0280
title: "SMTP 451 temporary failures for order emails"
category: "Dependency / third-party API"
apps: ["order-service"]
signatures: ["SMTP 451", "Temporary local problem"]
tags: ["email", "smtp", "third-party", "retry"]
---
## Symptoms
order-service logs `Failed to send order confirmation email for order <id>: SMTP 451 4.3.0 Temporary local problem, will retry in 300s`.

## Cause
The email relay asks senders to retry later (greylisting or a short relay problem). The notification worker retries automatically, so a few per hour are expected.

## Diagnostic steps
1. Check the rate of SMTP 451 errors and whether retries eventually succeed (no `giving up` lines).
2. Check the email relay status page.

## Resolution steps
1. No action at normal rates.
2. If failures persist for more than 1 hour, contact the email relay provider with the error and time window.

## Verification
Retries succeed and the error rate is back to a few per hour.
