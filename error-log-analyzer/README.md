# LogSage – AI-driven application error log analyzer and resolution guide

LogSage (working name) is a read-only AI copilot for application and IT operations teams. It turns raw error logs into a classified issue, a probable root cause and a cited resolution guide, each with a confidence score. Engineers upload a file or stream from Splunk, ELK or Loki; LogSage triages, explains and recommends, but never runs a fix.

**Stack:** LLM · RAG · LangChain + LangGraph · MCP tools · Streamlit / NiceGUI, with Drain3, Presidio, FastAPI, Qdrant/pgvector, LiteLLM + vLLM, Keycloak, Langfuse and OpenShift AI as recommended additions.

## Solution architecture

![LogSage solution architecture](docs/images/architecture.png)

Read it bottom up: client platforms feed the MCP layer, and the pipeline masks and clusters events before any model call. The LangGraph agent is the one component that both reasons and calls tools, through a per-role allowlist.

## End-to-end workflow

![LogSage analysis workflow](docs/images/workflow.png)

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

## UI mockup

A clickable Streamlit prototype with synthetic sample data. It runs on a Windows laptop: see [ui_mockup](ui_mockup/) and [Running LogSage locally on Windows](docs/local-windows-setup.md).

![Live triage board](docs/images/mockups/01-live-triage.png)

| Screen | Screenshot |
| --- | --- |
| Live triage board | [01-live-triage.png](docs/images/mockups/01-live-triage.png) |
| Upload and analyze | [02-upload-and-analyze.png](docs/images/mockups/02-upload-and-analyze.png) |
| Resolution guide, high confidence | [03-resolution-guide-high.png](docs/images/mockups/03-resolution-guide-high.png) |
| Resolution guide, low confidence and escalated | [04-resolution-guide-escalated.png](docs/images/mockups/04-resolution-guide-escalated.png) |
| Ask the logs | [05-ask-the-logs.png](docs/images/mockups/05-ask-the-logs.png) |
| Insights | [06-insights.png](docs/images/mockups/06-insights.png) |

## Documents

- [Full solution design (Markdown)](docs/solution-design.md): capability mapping, tech stack, AI pipeline, confidence scoring, MCP tool catalog, UI screens, security and RBAC, evaluation metrics, demo script and build plan
- [Solution design (PDF)](docs/TCS-Error-Log-Analyzer-solution-design.pdf)
- [Solution design (Word)](docs/TCS-Error-Log-Analyzer-solution-design.docx)
- [Running LogSage locally on Windows](docs/local-windows-setup.md): hardware, laptop substitutes for each component, setup steps and a demo-day checklist

## Constraints honoured

- Read-only access to client log data; no automated remediation
- PII and secrets masked before any LLM call
- Basic authentication and role-based access control
- Synthetic or anonymized data for development
