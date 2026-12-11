---
id: KB-0241
title: "Validation surge from a single partner integration"
category: "Data / validation"
apps: ["payments-api"]
signatures: ["Validation failed: field 'iban' does not match pattern for country", "does not match pattern for country", "Payment rejected by payments-api: 422 Unprocessable Entity"]
tags: ["validation", "partner", "iban", "422", "payments"]
---
## Symptoms
A sudden surge of `Validation failed: field 'iban' does not match pattern for country <CC> (partner=<id>)` warnings, almost all from one partner, with 422 responses at order-service and the gateway. Other clients are unaffected.

## Cause
The partner changed its integration (new SDK or schema version) and now sends IBANs in a different format, for example with spaces or lowercase letters. Our validation is correct; the data is not.

## Diagnostic steps
1. Group the failures by `partner` and by country to confirm one partner is the source.
2. Compare a failing payload with the IBAN pattern for that country (masked values only).
3. Check the partner's recent `Accepted payout batch from partner ... (schema=...)` lines for a schema change.

## Resolution steps
1. Contact the partner's technical contact (from the partner registry) with the failing pattern and ask them to fix or roll back their change.
2. [change] If the business approves, enable IBAN normalisation (strip spaces, uppercase) for that partner through the standard config change.
3. Do not disable validation.

## Verification
Validation failures from the partner return to near zero and their payouts succeed.
