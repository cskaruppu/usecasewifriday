---
id: KB-0211
title: "Request payload schema validation errors"
category: "Data / validation"
apps: []
signatures: ["schema validation failed", "JSONDecodeError", "ValidationError", "Validation failed: field"]
tags: ["validation", "schema", "payload", "client"]
---
## Symptoms
Requests are rejected with 400 or 422 and messages such as `schema validation failed`, `ValidationError` or `JSONDecodeError`.

## Cause
A client sends payloads that do not match the API schema, usually after the client or the schema changed.

## Diagnostic steps
1. Group the failures by client, endpoint and field.
2. Compare a failing payload (masked) with the schema version the service expects.

## Resolution steps
1. Contact the client's owner with the failing field and schema version.
2. [change] If the service schema changed by mistake, roll it back through the release process.

## Verification
Validation failures back to baseline.
