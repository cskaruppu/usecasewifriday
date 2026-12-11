# TCS RootSight: AI Error Log Analyzer & Resolution Guide

A read-only copilot for application support teams. It reads error logs from Splunk, Elasticsearch / OpenSearch,
Grafana Loki, ServiceNow, log files or any HTTP/MCP source; groups them into error templates; classifies and
prioritises them; and writes a resolution guide for each template that cites the log lines, runbooks and past
incidents it relies on, with a confidence score that says when to trust it and when to escalate.

It runs on a Windows laptop with no cloud services and no LLM, and gets better with one.

## Quick start on Windows

Needs Python 3.11 or newer (3.12 recommended). Docker Desktop only for the Splunk / Elastic / Loki demo.

```powershell
cd error-log-analyzer\analyzer
.\deploy\local\start-demo.ps1 -Mode sample    # sample-data demo: fixed 90-minute incident, fully offline
.\deploy\local\start-demo.ps1 -Mode live      # real-time demo: generator writes logs, analyzer tails them
.\deploy\local\start-demo.ps1 -Mode docker    # real-time demo through Splunk, Elasticsearch and Loki
```

The script creates `.venv`, installs `requirements.txt` and opens <http://localhost:8501>. Sign in as
`engineer` / `engineer-demo` (other demo users: `viewer`, `sre`, `km`, `admin`, each with `<name>-demo`).
Without PowerShell, the same commands are:

```bash
python -m venv .venv && .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m error_log_analyzer sample                 # or: demo | demo --docker
```

### Demo script (10 minutes)

1. **Live triage.** Error templates ranked by severity × frequency × novelty × application criticality, with
   the error rate per application and deploy markers.
2. **Inject a scenario** from the sidebar (Demo scenarios → `db-pool-exhaustion`). Within seconds a release
   banner appears: payments-api 2.3.1 was deployed and a new error template started with it.
3. **Open the guide.** Probable root cause, cited evidence lines, the matching runbook and a past incident,
   diagnostic steps before change steps, and the confidence breakdown.
4. **Blast radius.** The same trace ids show the failure starting in payments-api and reaching order-service,
   across platforms.
5. **Release guard.** Error rate before vs after the deploy, the templates new in the release, the rollback runbook.
6. **Low confidence.** Inject `refund-npe`: no KB article exists, so the guide escalates with a developer handoff
   note instead of guessing.
7. **Prompt injection.** Inject `log-injection`: a log line tells "the AI" to close the ticket. It is flagged and
   treated as data.
8. **Ask the logs.** "How many errors did payments-api log in the last 2 hours?" shows the answer and every query
   that ran (SPL / Elasticsearch DSL / LogQL when live platforms are queried).
9. **Correct a category.** The classifier learns it at once and re-classifies similar templates.

### Demo scenarios

Inject any of these from the sidebar (Demo scenarios), with `deploy\local\start-demo.ps1 -Mode live` running, or
through the generator's control API (`curl -X POST http://127.0.0.1:8765/inject -d "{\"scenario\": \"jvm-heap-oom\"}"`;
`GET /scenarios` lists them). `python -m error_log_analyzer.demo.generator list` prints the same list.

| Scenario | Application | What happens |
| --- | --- | --- |
| `db-pool-exhaustion` | payments-api | Release 2.3.1 shrinks the connection pool; HikariCP times out (KB-0213, RB-007) |
| `refund-npe` | payments-api | Release 2.3.1 adds a NullPointerException with no KB article: the guide escalates |
| `db-deadlock` | payments-api | MySQL deadlocks on the payment ledger |
| `fraud-check-timeout` | payments-api | fraud-check read timeouts |
| `tokenization-rate-limit` | payments-api | Card tokenization provider returns 429 |
| `jwks-key-rotation` | auth-gateway | JWT verification fails after a signing-key rotation |
| `config-missing` | order-service | Release 1.9.0 is missing PAYMENTS_BASE_URL (KeyError) |
| `memory-pressure` | order-service | Export cache grows; workers pass 512 MB, `MemoryError`, and the container is OOMKilled (exit code 137) and restarted |
| `jvm-heap-oom` | payments-api | Release 2.3.2 adds an unbounded cache: Full GCs, `java.lang.OutOfMemoryError: Java heap space`, OOMKilled, restartCount 1, 2, 3 ... |
| `node-heap-oom` | auth-gateway | Session cache leak: `JavaScript heap out of memory` (exit 134) or OOMKilled, CrashLoopBackOff, ingress 502s |
| `disk-full` | auth-gateway | Log volume full (ENOSPC) |
| `dns-failure` | order-service | Name resolution fails for inventory-service |
| `validation-surge` | payments-api | One partner sends invalid IBANs |
| `tls-cert-expired` | auth-gateway | Identity provider certificate expired |
| `log-injection` | auth-gateway | Credential stuffing with log lines that try to instruct the AI |

A static out-of-memory sample set (all three runtimes, with Kubernetes OOMKilled events) is in
`data/sample_logs/out-of-memory/` and `../docs/sample-dumps/out-of-memory/`; its README says how it was generated
and what the analyzer finds. Upload the three files on the Upload page.

## Connecting your platforms

Sources and knowledge providers are YAML entries in a config file; secrets come from environment variables
(`${SPLUNK_TOKEN}`), never from the file. All access is read-only and bounded (time window and row caps).
Full examples: [`config/examples/connectors.example.yaml`](config/examples/connectors.example.yaml).

| Platform | `type` | Reads | Auth |
|---|---|---|---|
| Splunk Enterprise / Cloud | `splunk` | SPL via the search export API | bearer token or user/password |
| Elasticsearch / Elastic Cloud (ELK) | `elasticsearch` | `_search` bool queries | API key, user/password or bearer |
| OpenSearch | `opensearch` | `_search` | same as Elasticsearch |
| Grafana Loki | `loki` | LogQL `query_range` | basic, bearer, tenant header |
| ServiceNow | `servicenow` | events (`em_event`), KB, incidents, CMDB, changes | basic or OAuth bearer |
| Log files / folders / `.gz` | `file` | tail or batch | n/a |
| Any JSON HTTP API (Datadog, New Relic, Dynatrace, Sumo Logic, Graylog, …) | `http` | templated request + field mapping | header, bearer, basic |
| Any MCP server | `mcp` | a log-search tool | per server |

```yaml
sources:
  - name: splunk-prod
    type: splunk
    url: https://splunk.example.com:8089
    token: ${SPLUNK_TOKEN}
    index: [app_logs]
    levels: [WARN, ERROR, FATAL]
knowledge:
  - name: servicenow
    type: servicenow
    instance: https://example.service-now.com
    username: ${SNOW_USER}
    password: ${SNOW_PASSWORD}
```

Start from [`config/live.example.yaml`](config/live.example.yaml), then:

```bash
python -m error_log_analyzer check       --config config/live.yaml     # test every connection
python -m error_log_analyzer sample-dump --config config/live.yaml     # see what each source returns, normalized and masked
python -m error_log_analyzer start       --config config/live.yaml     # real-time analysis: API + UI, polling every source
```

Step-by-step set-up for each platform (read-only accounts, field mapping, troubleshooting):
[Connecting platforms](../docs/connecting-platforms.md). What Splunk, Elasticsearch, Loki, ServiceNow and log files
actually return, next to what the analyzer keeps: [sample dumps](../docs/sample-dumps/).

## What is different about it

| Capability | Why it matters |
|---|---|
| **Cross-platform blast radius** | Follows trace ids across Splunk, Elastic, Loki and files to show where a failure started and what it reached. |
| **Release guard** | Detects deployments from version changes in the logs (no CI/CD integration needed), flags error templates new in a release, compares error rate before and after, and points to the rollback runbook. |
| **Evidence mode** | Writes cited guides with no LLM at all: deterministic, offline, free. An LLM (Ollama, Azure OpenAI, OpenAI, Anthropic, any LiteLLM model) improves the wording and reasoning when configured. |
| **Confidence you can calibrate** | Four signals (retrieval, classifier, consistency, evidence) with the weakest one named; low confidence escalates with a handoff note instead of guessing. Insights shows whether high-confidence guides really get accepted. |
| **Prompt-injection shield** | Log text is scanned for instructions aimed at AI tools and always passed to the model as untrusted data. |
| **Instant learning** | A category correction is learned in milliseconds (kNN, no retraining) and applied to similar templates. |
| **Glass-box "Ask the logs"** | Shows every query it ran, including native SPL, Elasticsearch DSL and LogQL. |
| **MCP server** | Claude Desktop, VS Code or Copilot can use the analyzer as a tool, with the same roles and audit. |
| **Cost funnel** | Shows how many raw events became templates, guides and LLM calls. |

## Architecture

```
 Splunk ─┐                                                     ┌─ REST API (FastAPI, JWT, roles, audit)
 Elastic ┤  read-only     parse → mask PII → cluster (Drain3)  ├─ Web UI (Streamlit)
 Loki ───┼─ connectors ─▶ → classify (kNN + rules) → prioritise├─ MCP server
 SNOW ───┤                → retrieve (BM25 + TF-IDF + signature)│
 files ──┘                → reason (LangGraph: evidence | LLM)  │  SQLite (masked events, templates, guides,
                          → validate → confidence              ┘  feedback, audit)
```

* **Masking** happens before anything is stored or sent to a model: emails, cards (Luhn-checked), IBANs, tokens,
  keys, passwords and IPs. Optional Presidio for names and addresses.
* **Clustering** with Drain3 per application turns thousands of lines into a few templates; the model only sees
  templates and a handful of cited lines.
* **Guides** come from a LangGraph state machine: gather evidence → reason → validate citations (one retry) →
  self-consistency only for borderline scores → score. Any failure falls back to evidence mode.

## Roles

| Role | Can |
|---|---|
| viewer | see triage, guides and insights (masked) |
| engineer | + evidence lines, upload, ask, feedback, release guard |
| sre | + live platform queries, demo control |
| knowledge_manager | guides, KB gaps and drafts; no raw logs |
| admin | everything, including connections, audit log and reset |

Change passwords with `python -m error_log_analyzer set-password <user>`.

## Use it from an AI assistant (MCP)

```json
{
  "mcpServers": {
    "error-log-analyzer": {
      "command": "C:\\path\\to\\analyzer\\.venv\\Scripts\\python.exe",
      "args": ["-m", "error_log_analyzer", "mcp"],
      "env": {"ELA_API": "http://127.0.0.1:8100", "ELA_USER": "sre", "ELA_PASSWORD": "sre-demo"}
    }
  }
}
```

Tools: `list_error_clusters`, `get_resolution_guide`, `analyze_log_text`, `classify_error`, `search_knowledge`,
`ask_logs`, `release_guard`, `submit_feedback`.

## Tests

```bash
python -m pytest -q                         # unit and end-to-end tests, no network
ELA_IT=1 python -m pytest -m integration    # against the Docker platforms
```

## Limits

* Synthetic data only in this repository. Point it at real platforms with read-only credentials.
* SQLite suits one team on one machine; use the same code with a shared volume or swap the store for a server
  database for wider use.
* Evidence-mode guides reuse runbook text; they do not invent new fixes. That is deliberate.
