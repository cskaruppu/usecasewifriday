"""Sample data for the LogSage UI mockup.

Every value here is synthetic and only exists to make the screens look real.
When the pipeline is built, replace these functions with calls to the API.
"""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

NOW = datetime(2026, 12, 11, 14, 32)
DEPLOY_TIME = datetime(2026, 12, 11, 14, 5)
RELEASE = "2.3.1"
PREVIOUS_RELEASE = "2.3.0"

CLIENTS = ["Demo Bank (synthetic)", "Demo Retail (synthetic)"]
APPS = ["payments-api", "order-service", "auth-gateway"]
ENVIRONMENTS = ["PROD", "UAT", "SIT"]
WINDOWS = ["1 hour", "6 hours", "24 hours"]


def error_rate() -> pd.DataFrame:
    """Errors per minute for the last 60 minutes, with a spike after the deploy."""
    rng = np.random.default_rng(7)
    times = [NOW - timedelta(minutes=59 - i) for i in range(60)]
    values = []
    for t in times:
        if t < DEPLOY_TIME:
            values.append(int(rng.normal(78, 9)))
        else:
            minutes_after = (t - DEPLOY_TIME).seconds // 60
            ramp = min(1.0, minutes_after / 4)
            values.append(int(78 + ramp * rng.normal(520, 45)))
    return pd.DataFrame({"time": times, "errors": values})


def _trend(new: bool, level: int, seed: int) -> list[int]:
    """Twelve 5-minute buckets. New templates are zero before the deploy."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(12):
        bucket_start = NOW - timedelta(minutes=60 - i * 5)
        if new and bucket_start < DEPLOY_TIME:
            out.append(0)
        else:
            out.append(max(0, int(rng.normal(level, level * 0.15))))
    return out


def clusters() -> pd.DataFrame:
    rows = [
        # id, template, count, category, severity, owner, new, confidence, status
        ("tpl-0042", "HikariPool-1 - Connection is not available, request timed out after <NUM>ms",
         6412, "Resource / pool exhaustion", "P2", "Payments Platform", True, 0.82, "Guide ready"),
        ("tpl-0043", "POST /v2/payments failed: 503 Service Unavailable (upstream=<*>)",
         3980, "Dependency / third-party API", "P2", "Payments Platform", True, 0.71, "Verify first"),
        ("tpl-0051", "Deadlock found when trying to get lock; try restarting transaction (table=<*>)",
         188, "Database", "P2", "Data Platform (DBA)", False, 0.58, "Verify first"),
        ("tpl-0044", "NullPointerException at RefundMapper.toDto(RefundMapper.java:<NUM>)",
         212, "Code defect", "P3", "Refunds squad", True, 0.41, "Escalated"),
        ("tpl-0008", "Read timed out calling fraud-check at <IP>:<NUM> after <NUM>ms",
         1530, "Network / timeout", "P3", "Risk integrations", False, 0.78, "Guide ready"),
        ("tpl-0025", "GC pause <NUM>ms exceeded threshold (heap used <NUM>%)",
         640, "Resource / memory", "P3", "Platform SRE", False, 0.66, "Verify first"),
        ("tpl-0029", "Card tokenization service returned 429 Too Many Requests",
         96, "Dependency / third-party API", "P3", "Card services", False, 0.84, "Guide ready"),
        ("tpl-0017", "JWT validation failed for user <EMAIL>: token expired at <TIMESTAMP>",
         2105, "Authentication", "P4", "Identity team", False, 0.93, "Guide ready"),
        ("tpl-0031", "Validation failed: field 'iban' does not match pattern for country <*>",
         1207, "Data / validation", "P4", "Payments Platform", False, 0.88, "Guide ready"),
        ("tpl-0012", "Config key 'payments.retry.backoff' missing, using default <NUM>",
         402, "Configuration", "P4", "Payments Platform", False, 0.90, "Guide ready"),
    ]
    first_seen = {
        "tpl-0042": "14:06", "tpl-0043": "14:06", "tpl-0044": "14:11", "tpl-0051": "Nov 28",
        "tpl-0008": "Oct 02", "tpl-0025": "Sep 15", "tpl-0029": "Dec 03", "tpl-0017": "Jun 21",
        "tpl-0031": "Aug 09", "tpl-0012": "Nov 30",
    }
    records = []
    for i, (cid, tpl, count, cat, sev, owner, new, conf, status) in enumerate(rows):
        records.append({
            "Cluster": cid,
            "Template (masked)": tpl,
            "Events": count,
            "Last 60 min": _trend(new, max(2, count // 12), seed=i),
            "First seen": f"{first_seen[cid]} · new" if new else first_seen[cid],
            "New since deploy": new,
            "Category": cat,
            "Severity": sev,
            "Owner team": owner,
            "Confidence": conf,
            "Guide": status,
        })
    return pd.DataFrame(records)


# --------------------------------------------------------------------------
# Upload and analyze
# --------------------------------------------------------------------------

SAMPLE_FILE = {
    "name": "payments-api_prod_2026-12-11.json.gz",
    "size": "6.8 MB",
    "lines": 48210,
    "format": "JSON lines",
    "app_guess": "payments-api (Java, Logback JSON encoder)",
    "multiline_joined": 1204,
    "time_range": "13:30 → 14:32 (62 min)",
    "templates": 214,
}

SAMPLE_RAW_MASKED = """\
{"ts":"2026-12-11T14:06:12.481Z","level":"ERROR","logger":"HikariPool","user":"<EMAIL>","client_ip":"<IP>","trace_id":"9f2c41e7a1d04b3e","msg":"HikariPool-1 - Connection is not available, request timed out after 30000ms"}
{"ts":"2026-12-11T14:06:12.483Z","level":"ERROR","logger":"PaymentController","card":"<CREDIT_CARD>","client_ip":"<IP>","trace_id":"9f2c41e7a1d04b3e","msg":"POST /v2/payments failed: 503 Service Unavailable"}
{"ts":"2026-12-11T14:06:13.019Z","level":"WARN","logger":"JwtFilter","authorization":"Bearer <TOKEN>","trace_id":"b71e09c2f4aa4d18","msg":"JWT validation failed for user <EMAIL>: token expired"}
{"ts":"2026-12-11T14:06:14.702Z","level":"ERROR","logger":"RefundMapper","iban":"<IBAN>","trace_id":"0c5d8e11a9b24f60","msg":"NullPointerException at RefundMapper.toDto(RefundMapper.java:88)","stack_trace":"java.lang.NullPointerException ... (31 frames joined)"}
{"ts":"2026-12-11T14:06:15.240Z","level":"ERROR","logger":"FraudClient","customer":"<PERSON>","trace_id":"e4a1f3c7720b4b9d","msg":"Read timed out calling fraud-check at <IP>:8443 after 5000ms"}"""

MASKING_SUMMARY = pd.DataFrame({
    "Entity": ["IP address", "Email", "Person name", "Bearer / API token", "IBAN", "Card number"],
    "Placeholder": ["<IP>", "<EMAIL>", "<PERSON>", "<TOKEN>", "<IBAN>", "<CREDIT_CARD>"],
    "Replaced": [4880, 312, 57, 96, 23, 4],
    "Detector": ["Regex", "Presidio + regex", "Presidio (spaCy NER)", "Regex", "Presidio", "Presidio + Luhn check"],
})

PARSED_PREVIEW = pd.DataFrame({
    "timestamp": ["14:06:12.481", "14:06:12.483", "14:06:13.019", "14:06:14.702", "14:06:15.240"],
    "level": ["ERROR", "ERROR", "WARN", "ERROR", "ERROR"],
    "service": ["payments-api"] * 5,
    "trace_id": ["9f2c41e7…", "9f2c41e7…", "b71e09c2…", "0c5d8e11…", "e4a1f3c7…"],
    "template_id": ["tpl-0042", "tpl-0043", "tpl-0017", "tpl-0044", "tpl-0008"],
    "message (masked)": [
        "HikariPool-1 - Connection is not available, request timed out after 30000ms",
        "POST /v2/payments failed: 503 Service Unavailable",
        "JWT validation failed for user <EMAIL>: token expired",
        "NullPointerException at RefundMapper.toDto(RefundMapper.java:88)",
        "Read timed out calling fraud-check at <IP>:8443 after 5000ms",
    ],
})

PIPELINE_STAGES = [
    ("Parse and normalize", "48,210 lines → 47,006 events (1,204 stack traces joined)", "1.8 s"),
    ("Mask PII and secrets", "5,372 values replaced across 6 entity types", "2.4 s"),
    ("Cluster (Drain3)", "214 templates; 3 new since release 2.3.1", "0.9 s"),
    ("Prioritize", "Severity × frequency × novelty × app criticality", "0.1 s"),
    ("Classify", "198 templates by kNN, 16 sent to the LLM", "3.2 s"),
    ("Retrieve and reason", "Guides for 9 new templates; 205 reused from cache", "11.6 s"),
]


# --------------------------------------------------------------------------
# Resolution guides
# --------------------------------------------------------------------------

GUIDES = {
    "tpl-0042": {
        "summary": "payments-api cannot get DB connections since release 2.3.1",
        "category": "Resource / connection pool exhaustion",
        "severity": "P2",
        "new": True,
        "root_cause": "The connection pool's maximum size was lowered from 50 to 10 in the 2.3.1 config "
                      "(`spring.datasource.hikari.maximum-pool-size`). Under normal checkout load all 10 "
                      "connections are busy, so requests wait 30 s and then fail.",
        "hypotheses": [
            {"cause": "Pool size reduced from 50 to 10 in release 2.3.1", "likelihood": 0.70,
             "evidence": ["log:118", "log:119", "deploy:2.3.1"]},
            {"cause": "Slow queries holding connections longer than usual", "likelihood": 0.20,
             "evidence": ["KB-0213"]},
            {"cause": "Database server connection limit reached", "likelihood": 0.10,
             "evidence": ["No supporting lines in DB logs"]},
        ],
        "log_lines": [
            (116, "14:05:02.118", "INFO", "deploy-agent", "Rollout payments-api 2.3.1 started (config rev c7f1e2a)", False),
            (117, "14:05:38.554", "INFO", "payments-api", "Started PaymentsApplication in 31.2 seconds", False),
            (118, "14:05:40.903", "INFO", "payments-api", "HikariPool-1 - configuration: maximumPoolSize=10, connectionTimeout=30000", True),
            (119, "14:06:11.002", "WARN", "payments-api", "HikariPool-1 - Pool stats (total=10, active=10, idle=0, waiting=37)", True),
            (120, "14:06:12.481", "ERROR", "payments-api", "HikariPool-1 - Connection is not available, request timed out after 30000ms", True),
            (121, "14:06:12.483", "ERROR", "payments-api", "POST /v2/payments failed: 503 Service Unavailable (trace 9f2c41e7…)", False),
            (122, "14:06:12.497", "WARN", "checkout-web", "Upstream payments-api returned 503, retrying (1/3)", False),
        ],
        "steps": [
            ("Diagnostic", "Check active vs. maximum pool connections on the payments-api DB pool dashboard.", "KB-0213"),
            ("Diagnostic", "Compare `maximum-pool-size` between the 2.3.0 and 2.3.1 config (rev c7f1e2a).", "deploy:2.3.1"),
            ("Change – human approval", "Restore `maximum-pool-size` to 50 through the standard change process.", "KB-0213"),
            ("Change – human approval", "If errors continue 15 minutes after the change, roll back payments-api to 2.3.0.", "RB-007"),
        ],
        "verification": "Error rate for tpl-0042 returns to baseline (under 5 per minute) within 15 minutes of the change.",
        "signals": {"Retrieval": 0.88, "Classifier": 0.91, "Consistency": 0.67, "Evidence": 0.80},
        "signal_notes": {
            "Retrieval": "Reranker score of KB-0213",
            "Classifier": "kNN probability for this category",
            "Consistency": "2 of 3 sampled answers agree",
            "Evidence": "8 of 10 claims cite a line or passage",
        },
        "similar": [
            ("INC-10234", "Aug 14, 2026", "DB pool exhausted after config change", "Resolved in 42 min", 0.93),
            ("INC-09871", "May 2, 2026", "Slow settlement query held connections", "Resolved in 3 h 10 min", 0.71),
        ],
        "sources": [
            ("KB-0213", "HikariCP pool exhaustion: diagnosis and fix"),
            ("RB-007", "payments-api rollback runbook"),
        ],
        "context": {
            "Version": "2.3.1 (deployed 14:05, 27 min ago)",
            "Previous version": "2.3.0",
            "Environment": "PROD",
            "Owner team": "Payments Platform",
            "Criticality": "Tier 1 (CMDB)",
            "Upstream callers": "checkout-web, order-service",
        },
    },
    "tpl-0044": {
        "summary": "Refund requests fail with a NullPointerException in RefundMapper",
        "category": "Code defect",
        "severity": "P3",
        "new": True,
        "root_cause": None,
        "hypotheses": [
            {"cause": "Refunds created before 2.3.1 have no currency, and the new mapper does not handle null",
             "likelihood": 0.45, "evidence": ["log:88", "deploy:2.3.1"]},
            {"cause": "The upstream refund-ledger response changed shape", "likelihood": 0.30,
             "evidence": ["No matching KB article"]},
            {"cause": "Partial data migration on the refunds table", "likelihood": 0.25,
             "evidence": ["No supporting lines"]},
        ],
        "log_lines": [
            (86, "14:11:03.220", "INFO", "payments-api", "GET /v2/refunds/<ID> from refund-portal", False),
            (87, "14:11:03.241", "DEBUG", "payments-api", "Loaded refund <ID> (status=PENDING, currency=null)", True),
            (88, "14:11:03.244", "ERROR", "payments-api", "NullPointerException at RefundMapper.toDto(RefundMapper.java:88)", True),
            (89, "14:11:03.244", "ERROR", "payments-api", "  Cannot invoke \"Currency.getCode()\" because \"refund.getCurrency()\" is null", True),
            (90, "14:11:03.251", "WARN", "refund-portal", "Refund detail page returned 500", False),
        ],
        "steps": [
            ("Diagnostic", "Count refunds with a null currency created before 14:05 today.", "log:87"),
            ("Diagnostic", "Diff RefundMapper between 2.3.0 and 2.3.1 for currency handling.", "deploy:2.3.1"),
        ],
        "verification": None,
        "signals": {"Retrieval": 0.18, "Classifier": 0.70, "Consistency": 0.33, "Evidence": 0.50},
        "signal_notes": {
            "Retrieval": "No KB article above the relevance threshold",
            "Classifier": "kNN probability for this category",
            "Consistency": "1 of 3 sampled answers agree",
            "Evidence": "2 of 4 claims cite a line",
        },
        "similar": [],
        "sources": [],
        "context": {
            "Version": "2.3.1 (deployed 14:05, 27 min ago)",
            "Previous version": "2.3.0",
            "Environment": "PROD",
            "Owner team": "Refunds squad",
            "Criticality": "Tier 2 (CMDB)",
            "Upstream callers": "refund-portal",
        },
        "handoff": """\
[LogSage] Refund detail fails with NullPointerException after 2.3.1

Service:      payments-api 2.3.1 (PROD), owner: Refunds squad
Template:     tpl-0044, 212 events since 14:11, new since deploy
Error:        NullPointerException at RefundMapper.toDto(RefundMapper.java:88)
              Cannot invoke "Currency.getCode()" because "refund.getCurrency()" is null
Suspected:    RefundMapper.toDto() in 2.3.1 assumes currency is set;
              refunds created before the release can have currency=null
Repro hint:   GET /v2/refunds/{id} for a PENDING refund created before 14:05 today
Trace IDs:    0c5d8e11a9b24f60, 5be0a7c4d2e14a33
Confidence:   0.41 (low) – no matching KB article or past incident""",
    },
}


# --------------------------------------------------------------------------
# Ask the logs
# --------------------------------------------------------------------------

CHAT = [
    {"role": "user", "content": "Did this pool exhaustion happen in UAT before the release?"},
    {
        "role": "assistant",
        "content": "**Yes.** The same template (tpl-0042) appeared **214 times in UAT on Dec 9** between "
                   "10:12 and 11:40, starting 6 minutes after 2.3.1-rc2 was deployed there. "
                   "It stopped when UAT was redeployed with rc3, so it was not raised as a ticket. "
                   "No KB article or incident links it to that rollout.",
        "query_label": "LogQL · Loki via Grafana MCP · read-only",
        "query": 'sum by (env) (\n  count_over_time(\n    {app="payments-api", env="uat"}\n'
                 '      |= "Connection is not available" [1d]\n  )\n)',
        "table": pd.DataFrame({
            "Day": ["Dec 5", "Dec 6", "Dec 7", "Dec 8", "Dec 9", "Dec 10", "Dec 11"],
            "UAT events": [0, 0, 0, 0, 214, 0, 0],
        }),
        "sources": ["Loki · env=uat · Dec 5 – Dec 11 · 7 rows", "Incidents search · no match",
                    "Deployments · rc2 → UAT Dec 9 10:06, rc3 → UAT Dec 9 11:38"],
    },
    {"role": "user", "content": "Is there a runbook for rolling back payments-api?"},
    {
        "role": "assistant",
        "content": "Yes, **RB-007 payments-api rollback runbook**. In short:\n\n"
                   "1. Raise an emergency change and get approval from the Payments Platform on-call lead.\n"
                   "2. Re-deploy the previous image tag through the GitOps pipeline (do not edit the cluster directly).\n"
                   "3. Watch the error-rate panel for 15 minutes, then close the change.\n\n"
                   "LogSage cannot run these steps; they are for a human to carry out.",
        "query_label": "KB search · logsage-kb MCP server",
        "query": 'search_kb(query="rollback payments-api", app="payments-api", top_k=5)',
        "table": None,
        "sources": ["RB-007 payments-api rollback runbook (score 0.91)",
                    "KB-0150 GitOps release and rollback guide (score 0.64)"],
    },
]


# --------------------------------------------------------------------------
# Insights (illustrative values for the mockup, not measured results)
# --------------------------------------------------------------------------

def mttd_trend() -> pd.DataFrame:
    return pd.DataFrame({
        "week": ["Oct 20", "Oct 27", "Nov 3", "Nov 10", "Nov 17", "Nov 24", "Dec 1", "Dec 8"],
        "minutes": [31, 24, 19, 16, 14, 12, 11, 11],
    })


MANUAL_BASELINE_MIN = 38


def top_templates() -> pd.DataFrame:
    return pd.DataFrame({
        "template": [
            "tpl-0017 JWT token expired",
            "tpl-0008 fraud-check read timeout",
            "tpl-0031 IBAN validation failed",
            "tpl-0025 GC pause over threshold",
            "tpl-0012 Missing retry config key",
            "tpl-0029 Tokenization 429",
        ],
        "events": [41200, 28750, 19400, 9800, 7100, 3300],
    })


def calibration() -> pd.DataFrame:
    return pd.DataFrame({
        "confidence": [0.35, 0.45, 0.55, 0.65, 0.75, 0.85, 0.95],
        "accepted": [0.22, 0.38, 0.51, 0.63, 0.77, 0.86, 0.93],
        "guides": [18, 26, 41, 63, 88, 120, 74],
    })


KB_GAPS = pd.DataFrame({
    "Cluster": ["tpl-0044", "tpl-0051", "tpl-0025"],
    "Template": [
        "NullPointerException at RefundMapper.toDto(...)",
        "Deadlock found when trying to get lock (table=<*>)",
        "GC pause <NUM>ms exceeded threshold",
    ],
    "Events (30 days)": [212, 1840, 9800],
    "Status": ["No article", "Draft from accepted fix", "No article"],
})

MCP_CONNECTIONS = pd.DataFrame({
    "Server": ["Grafana MCP (Loki)", "Splunk MCP Server", "Elastic Agent Builder MCP",
               "logsage-kb", "logsage-incidents", "logsage-context"],
    "Client": ["Demo Bank (synthetic)"] * 6,
    "Mode": ["Read-only"] * 6,
    "Limits": ["24 h · 5,000 rows", "24 h · 5,000 rows", "24 h · 5,000 rows", "top 5", "top 5", "±5 min"],
    "Status": ["Connected", "Not configured", "Not configured", "Connected", "Connected", "Connected"],
})
