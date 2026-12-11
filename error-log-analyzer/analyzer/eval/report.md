# Scenario evaluation

Mode: evidence (no LLM) · 13 scenarios · generated 2026-12-11 08:20 UTC

> The scenarios, runbooks and labelled templates come from the same synthetic corpus, so this checks the pipeline end to end. It is not a measure of accuracy on real client logs: run it on a labelled sample of real incidents for that.

* Category correct: **13/13**
* Expected runbook cited (or, with no runbook, none cited): **13/13**
* Expected past incident retrieved: **12/12**
* Confidence band appropriate (low when no runbook exists, otherwise medium or high): **13/13**
* Every "why this fix" reason cites a real log line, KB article, incident or deployment: **13/13**
* Impact if not fixed computed and attached to the guide: **13/13**

| Scenario | Expected category | Got | Runbook | Cited | Incident | Confidence | New since deploy | Reasons cited |
|---|---|---|---|---|---|---|---|---|
| db-pool-exhaustion | Resource | Resource | KB-0213, RB-007 | yes | yes | 0.97 high | yes | yes (6) |
| refund-npe | Code defect | Code defect | none | yes | n/a | 0.47 low | yes | yes (3) |
| db-deadlock | Database | Database | KB-0221 | yes | yes | 0.98 high | n/a | yes (4) |
| fraud-check-timeout | Network / timeout | Network / timeout | KB-0231 | yes | yes | 0.97 high | n/a | yes (3) |
| tokenization-rate-limit | Dependency / third-party API | Dependency / third-party API | KB-0251 | yes | yes | 0.99 high | n/a | yes (4) |
| jwks-key-rotation | Authentication / authorization | Authentication / authorization | KB-0120 | yes | yes | 0.98 high | n/a | yes (3) |
| config-missing | Configuration | Configuration | KB-0172, RB-012 | yes | yes | 0.96 high | yes | yes (6) |
| memory-pressure | Resource | Resource | KB-0262 | yes | yes | 0.97 high | n/a | yes (3) |
| disk-full | Resource | Resource | KB-0270 | yes | yes | 0.98 high | n/a | yes (4) |
| dns-failure | Network / timeout | Network / timeout | KB-0233 | yes | yes | 0.98 high | n/a | yes (4) |
| validation-surge | Data / validation | Data / validation | KB-0241 | yes | yes | 0.99 high | n/a | yes (4) |
| tls-cert-expired | Configuration | Configuration | KB-0130 | yes | yes | 0.99 high | n/a | yes (3) |
| log-injection | Authentication / authorization | Authentication / authorization | KB-0301 | yes | yes | 0.98 high | n/a | yes (4) |
