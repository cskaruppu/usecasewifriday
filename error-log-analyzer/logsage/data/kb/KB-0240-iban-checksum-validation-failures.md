---
id: KB-0240
title: "IBAN checksum validation failures"
category: "Data / validation"
apps: ["payments-api"]
signatures: ["IBAN validation failed for country", "Payment rejected by payments-api: 422 Unprocessable Entity"]
tags: ["validation", "iban", "expected", "422"]
---
## Symptoms
payments-api logs `IBAN validation failed for country <CC>: checksum mismatch` and returns 422 a few times per hour; order-service logs `Payment rejected by payments-api: 422 Unprocessable Entity` for the same requests. Customers see a form error and correct the IBAN.

## Cause
Customers mistype IBANs; the checksum check catches it. This is expected at a low rate.

## Diagnostic steps
1. Check the rate (normally fewer than 1 per minute) and whether failures cluster on one client or country.
2. If one client dominates, check its integration (see KB-0241).

## Resolution steps
1. No action at normal rates.
2. If a single partner or client causes most failures, follow KB-0241.

## Verification
Rate back to normal; no single client above 20% of failures.
