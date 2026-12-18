# RootSight: AI Error Log Analyzer & Resolution Guide

A read-only AI copilot for application and IT operations teams. It turns raw error logs into a classified issue, a probable root cause and a cited resolution guide, each with a confidence score. It reads logs from Splunk, Elasticsearch / OpenSearch (ELK), Grafana Loki, ServiceNow, log files, any JSON HTTP API or any MCP server. It triages, explains and recommends, but never runs a fix.

**The platform is built and runs on a Windows laptop**: [analyzer/](analyzer/) holds the code, and [Running it on Windows](docs/local-windows-setup.md) gives the setup steps and the sample-data and real-time demos.

![Incident workspace: one incident with its severity, confidence, impact and cited guide](docs/images/screenshots/03-incident-workspace.png)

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

## How it looks

Screens from the sample-data demo (`python -m error_log_analyzer sample`), signed in as `admin`. All data is synthetic. Click a screen to open it full size.

<table>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/00-sign-in.png"><img src="docs/images/screenshots/00-sign-in.png" alt="Sign in"></a><br><b>Sign in</b>. Five roles and demo sign-ins. Sessions are read-only and audited.</td><td width="50%" valign="top"><a href="docs/images/screenshots/01-operations-overview.png"><img src="docs/images/screenshots/01-operations-overview.png" alt="Operations overview"></a><br><b>Operations overview</b>. Error heatmap by client, application, environment or cloud; new vs known errors; SLA risk.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/02-live-triage.png"><img src="docs/images/screenshots/02-live-triage.png" alt="Live triage"></a><br><b>Live triage</b>. Error templates ranked by severity, frequency, novelty and business criticality, with deploy markers.</td><td width="50%" valign="top"><a href="docs/images/screenshots/03-incident-workspace.png"><img src="docs/images/screenshots/03-incident-workspace.png" alt="Incident workspace"></a><br><b>Incident workspace</b>. One incident: why it is P1, the confidence breakdown, impact if not fixed, blast radius and the cited guide.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/04-queues.png"><img src="docs/images/screenshots/04-queues.png" alt="Queues"></a><br><b>Queues</b>. Incidents routed by the confidence of their guide: act now, L2/L3 review or the SME queue.</td><td width="50%" valign="top"><a href="docs/images/screenshots/05-release-guard.png"><img src="docs/images/screenshots/05-release-guard.png" alt="Release guard"></a><br><b>Release guard</b>. Deployments found from version changes in the logs; error rate before and after; templates new in the release.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/06-ask-the-logs.png"><img src="docs/images/screenshots/06-ask-the-logs.png" alt="Ask the logs"></a><br><b>Ask the logs</b>. Plain-English questions answered with read-only tools, every query shown (SPL, Elasticsearch DSL, LogQL).</td><td width="50%" valign="top"><a href="docs/images/screenshots/07-upload.png"><img src="docs/images/screenshots/07-upload.png" alt="Upload and analyze"></a><br><b>Upload and analyze</b>. Drop log files in any common format; stack traces joined and personal data masked before analysis.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/08-insights.png"><img src="docs/images/screenshots/08-insights.png" alt="Insights"></a><br><b>Insights</b>. Diagnosis time, accuracy and confidence calibration, computed from this installation's own activity.</td><td width="50%" valign="top"><a href="docs/images/screenshots/09-reports.png"><img src="docs/images/screenshots/09-reports.png" alt="Reports"></a><br><b>Reports</b>. Shift handover and service health report, written from the analyzed incidents; download as Markdown.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/10-knowledge-hub.png"><img src="docs/images/screenshots/10-knowledge-hub.png" alt="Knowledge hub"></a><br><b>Knowledge hub</b>. Runbooks, known errors and past incidents, with outdated or missing ones flagged and a two-person review.</td><td width="50%" valign="top"><a href="docs/images/screenshots/11-integrations.png"><img src="docs/images/screenshots/11-integrations.png" alt="Integrations"></a><br><b>Integrations</b>. Add and test log platforms, knowledge sources, hand-off targets and the AI model at runtime.</td></tr>
<tr><td width="50%" valign="top"><a href="docs/images/screenshots/12-governance.png"><img src="docs/images/screenshots/12-governance.png" alt="Governance"></a><br><b>Governance</b>. Who can see what, masking rules, retention, every model call and the audit log.</td></tr>
</table>

## Folder structure

```text
error-log-analyzer/
├── README.md                 this page
├── analyzer/                 the platform (Python 3.11+); full layout in analyzer/README.md
│   ├── error_log_analyzer/   the application package; python -m error_log_analyzer starts it (__main__.py)
│   │   ├── connectors/       read-only log sources: Splunk, Elasticsearch / OpenSearch, Loki, ServiceNow, files, HTTP, MCP
│   │   ├── pipeline/         parse → mask PII → cluster (Drain3) → classify → retrieve (RAG) → score
│   │   ├── agent/            root-cause agent (LangGraph), prompts, the LLM chain, "Ask the logs"
│   │   ├── knowledge/        KB, incident, CMDB and deployment providers
│   │   ├── ops/              console features: overview, queues, reports, hand-off, governance, AI model settings
│   │   ├── api/              REST API (FastAPI): sign-in, roles, audit
│   │   ├── ui/               web console (Streamlit): app.py, one file per screen in views/, design system
│   │   └── demo/             synthetic log generator and fault scenarios
│   ├── config/               run profiles (sample, demo, live) and connector / model-chain examples
│   ├── data/                 synthetic KB articles, incidents, CMDB, deployments and sample logs
│   ├── deploy/local/         Windows one-click setup scripts and the Docker Splunk / Elastic / Loki stack
│   ├── tests/                unit and end-to-end tests (no network)
│   ├── eval/                 scenario evaluation and its report
│   └── .vscode/              one-click VS Code tasks (setup, model check, start the demo)
├── docs/                     solution design (Markdown, Word, PDF), setup guides, sample dumps, workbook, images
│   └── images/screenshots/   the screens shown above
└── ui_mockup/                the early clickable mock-up (illustrative numbers only)
```

## Solution architecture

### As built (what runs in the demo)

![RootSight as-built architecture](docs/images/architecture-as-built.png)

Read it bottom up. Read-only connectors pull error events; the pipeline parses, scans for prompt injection, masks and
clusters them before any model call. The hybrid retriever (BM25 + TF-IDF over the KB and past incidents) builds the
evidence pack, and the LangGraph agent sends it through the model chain: GenAI Lab LiteLLM gateway, then Claude,
then a local Ollama model, with evidence mode (no LLM) as the last fallback. Everything is stored in one local SQLite file.

### Target architecture (production roadmap)

![RootSight target architecture](docs/images/architecture.png)

The production design from the [solution design](docs/RootSight-solution-design.pdf): Keycloak SSO, vector search with
Qdrant and bge-m3 embeddings, PostgreSQL, Redis / Kafka, Langfuse tracing and GPU model serving. The demo keeps the same
layers and the same rules (read-only, mask before any model call, cite every claim) with lighter components.

## End-to-end workflow

![RootSight analysis workflow](docs/images/workflow.png)

Known templates reuse a cached guide, so the LLM runs only for new patterns. Guides scoring below 0.5 escalate with a
developer note. Every rating flows back: category corrections retrain the classifier at once, accepted guides stay
cached, and guides can be proposed as KB updates with a two-person review. In the demo the feedback store is SQLite.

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

- [Platform README](analyzer/README.md): quick start, demo script, connectors, [code layout](analyzer/README.md#code-layout), [how a captured log reaches the LLM](analyzer/README.md#how-a-captured-log-reaches-the-llm), roles, MCP set-up, tests and limits
- [Guardrails, LLM use and model routing (Excel)](docs/RootSight-guardrails-llm-routing.xlsx)
- [Solution overview (PowerPoint, 5 slides): problem statement, solution, architecture, technology stack, trust and path to production](docs/RootSight-solution-overview.pptx)
- [Technical stack and architecture (PowerPoint, 2 slides)](docs/RootSight-tech-stack.pptx)
- [Leadership briefing with demo plan (PowerPoint, 6 slides, talk track in speaker notes)](docs/RootSight-leadership-briefing.pptx)
- [Running it on Windows](docs/local-windows-setup.md): hardware, the three demo modes, Docker platforms, optional LLM, connecting your own platforms, troubleshooting
- [Connecting platforms](docs/connecting-platforms.md): real-time analysis of your own Splunk, Elastic, Loki, ServiceNow or other platforms, step by step
- [Sample dumps](docs/sample-dumps/): what each platform returns, raw, and what the analyzer keeps after normalizing and masking
- [Full solution design (Markdown)](docs/solution-design.md): capability mapping, tech stack, AI pipeline, confidence scoring, MCP tool catalog, UI screens, security and RBAC, evaluation metrics, demo script and build plan
- [Solution design (PDF)](docs/RootSight-solution-design.pdf)
- [Solution design (Word)](docs/RootSight-solution-design.docx)
- Diagrams: [as-built architecture](docs/images/architecture-as-built.png), [target architecture](docs/images/architecture.png), [workflow](docs/images/workflow.png), [screenshots](docs/images/screenshots/)
- [ServiceNow developer instance](docs/servicenow-pdi.md): loading the demo KB and incidents into a free ServiceNow instance

## Constraints honoured

- Read-only access to client log data; no automated remediation
- PII and secrets masked before anything is stored or sent to an LLM
- Sign-in with five roles and an audit log of every query, guide and rating
- Synthetic data only in this repository
