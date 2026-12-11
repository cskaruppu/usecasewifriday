# TCS RootSight: AI Error Log Analyzer & Resolution Guide

A read-only AI copilot for application and IT operations teams. It turns raw error logs into a classified issue, a probable root cause and a cited resolution guide, each with a confidence score. It reads logs from Splunk, Elasticsearch / OpenSearch (ELK), Grafana Loki, ServiceNow, log files, any JSON HTTP API or any MCP server. It triages, explains and recommends, but never runs a fix.

**The platform is built and runs on a Windows laptop**: [analyzer/](analyzer/) holds the code, and [Running it on Windows](docs/local-windows-setup.md) gives the setup steps and the sample-data and real-time demos.

![Live triage board](docs/images/screenshots/01-triage.png)

## What it does

| Capability | What you see |
| --- | --- |
| Live triage | Error templates ranked by severity, frequency, novelty and application criticality, with error rates per application and deploy markers |
| Resolution guide | Probable root cause, hypotheses with evidence lines, diagnostic steps before change steps, cited runbooks and past incidents, and a confidence score with its four signals |
| Cross-platform blast radius | Trace ids followed across Splunk, Elastic, Loki and files to show where a failure started and what it reached |
| Release guard | Deployments detected from version changes in the logs, error rate before and after, templates new in the release, the rollback runbook |
| Ask the logs | Plain-language questions, answered with every query shown, including native SPL, Elasticsearch DSL and LogQL |
| Prompt-injection shield | Log lines that address AI tools are flagged and always passed to a model as untrusted data |
| Evidence mode | Cited guides with no LLM: offline and repeatable. Any LiteLLM model (Ollama, Azure OpenAI, OpenAI, Anthropic) improves them when configured |
| Learning | A category correction is learned at once and applied to similar templates; accepted guides become KB drafts |
| MCP server | Claude Desktop, VS Code or Copilot can use the analyzer as a tool, under the same roles and audit log |

| Screen | Screenshot |
| --- | --- |
| Resolution guide | [02-guide.png](docs/images/screenshots/02-guide.png) |
| Release guard | [03-release-guard.png](docs/images/screenshots/03-release-guard.png) |
| Ask the logs | [04-ask.png](docs/images/screenshots/04-ask.png) |
| Upload and analyze | [05-upload.png](docs/images/screenshots/05-upload.png) |
| Insights | [06-insights.png](docs/images/screenshots/06-insights.png) |
| Knowledge | [07-knowledge.png](docs/images/screenshots/07-knowledge.png) |
| Sources and audit | [08-sources.png](docs/images/screenshots/08-sources.png) |

## Solution architecture

![Error Log Analyzer solution architecture](docs/images/architecture.png)

Read it bottom up: client platforms feed the MCP layer, and the pipeline masks and clusters events before any model call. The LangGraph agent is the one component that both reasons and calls tools, through a per-role allowlist.

## End-to-end workflow

![Error Log Analyzer analysis workflow](docs/images/workflow.png)

Known templates reuse a cached guide, so the LLM runs only for new patterns. Guides scoring below 0.5 escalate with a developer note, and every rating flows back into the cache, reranker and KB.

## Use cases

| # | Persona | Use case | Phase |
| --- | --- | --- | --- |
| 1 | L1 support engineer | Triage an error burst | MVP |
| 2 | L2/L3 maintenance engineer | Diagnose a root cause | MVP |
| 3 | Any engineer | Ask the logs and the KB | MVP |
| 4 | SRE / on-call | Release guard | Pilot |
| 5 | Developer / dev lead | Bug handoff note | Pilot |
| 6 | Shift lead | Shift handover summary | Pilot |
| 7 | Knowledge manager | KB gap analysis | Production |
| 8 | Service delivery manager | SLA and quality view | Production |

## Documents

- [Platform README](analyzer/README.md): quick start, demo script, connectors, roles, MCP set-up, tests and limits
- [Running it on Windows](docs/local-windows-setup.md): hardware, the three demo modes, Docker platforms, optional LLM, connecting your own platforms, troubleshooting
- [Connecting platforms](docs/connecting-platforms.md): real-time analysis of your own Splunk, Elastic, Loki, ServiceNow or other platforms, step by step
- [Sample dumps](docs/sample-dumps/): what each platform returns, raw, and what the analyzer keeps after normalizing and masking
- [Full solution design (Markdown)](docs/solution-design.md): capability mapping, tech stack, AI pipeline, confidence scoring, MCP tool catalog, UI screens, security and RBAC, evaluation metrics, demo script and build plan
- [Solution design (PDF)](docs/TCS-Error-Log-Analyzer-solution-design.pdf)
- [Solution design (Word)](docs/TCS-Error-Log-Analyzer-solution-design.docx)

## Constraints honoured

- Read-only access to client log data; no automated remediation
- PII and secrets masked before anything is stored or sent to an LLM
- Sign-in with five roles and an audit log of every query, guide and rating
- Synthetic data only in this repository
