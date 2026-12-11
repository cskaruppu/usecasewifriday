"""Shared data models.

Every connector returns ``LogEvent`` objects and every knowledge provider returns
``KBArticle`` / ``Incident`` / ``AppMeta`` objects, so the pipeline never needs to
know which monitoring or ITSM product the data came from.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

LEVELS = ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
LEVEL_RANK = {name: i for i, name in enumerate(LEVELS)}

CATEGORIES = [
    "Database",
    "Network / timeout",
    "Authentication / authorization",
    "Configuration",
    "Dependency / third-party API",
    "Resource",
    "Code defect",
    "Data / validation",
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Log data
# ---------------------------------------------------------------------------


class LogEvent(BaseModel):
    """One log record in a common schema, aligned with the OpenTelemetry log data model."""

    timestamp: datetime
    level: str = "INFO"
    service: str = "unknown"
    message: str
    trace_id: str | None = None
    span_id: str | None = None
    host: str | None = None
    env: str | None = None
    version: str | None = None
    logger: str | None = None
    stack_trace: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    source: str = ""        # connector instance name, e.g. "splunk-local"
    source_type: str = ""   # connector type, e.g. "splunk", "elasticsearch", "file"
    raw: str | None = None  # original text; always masked before it is stored

    @property
    def level_rank(self) -> int:
        return LEVEL_RANK.get(self.level, LEVEL_RANK["INFO"])


class LogQuery(BaseModel):
    """A read-only, bounded request for log events. Connectors must honour every cap."""

    start: datetime
    end: datetime
    services: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)  # empty means all levels
    text: str | None = None                            # free-text filter
    text_any: list[str] = Field(default_factory=list)  # match any of these phrases (on top of ``text``)
    trace_ids: list[str] = Field(default_factory=list)
    env: str | None = None
    max_rows: int = 5000
    native: str | None = None  # native query (SPL, ES query DSL as JSON, LogQL); overrides filters


class ConnectionStatus(BaseModel):
    ok: bool
    detail: str = ""
    latency_ms: float | None = None
    version: str | None = None


# ---------------------------------------------------------------------------
# Knowledge, incidents and CMDB
# ---------------------------------------------------------------------------


class KBArticle(BaseModel):
    id: str
    title: str
    category: str = ""
    apps: list[str] = Field(default_factory=list)
    signatures: list[str] = Field(default_factory=list)  # error strings this article covers
    tags: list[str] = Field(default_factory=list)
    symptoms: str = ""
    cause: str = ""
    diagnostic_steps: list[str] = Field(default_factory=list)
    resolution_steps: list[str] = Field(default_factory=list)  # "[change] ..." marks a change step
    verification: str = ""
    body: str = ""
    source: str = "local"
    url: str | None = None
    updated_at: datetime | None = None  # last reviewed or updated; old articles are flagged as outdated


class Incident(BaseModel):
    id: str
    title: str
    description: str = ""
    resolution: str = ""
    category: str = ""
    service: str = ""
    error_signature: str = ""
    opened_at: datetime | None = None
    resolved_at: datetime | None = None
    kb_refs: list[str] = Field(default_factory=list)
    source: str = "local"
    url: str | None = None

    @property
    def minutes_to_resolve(self) -> float | None:
        if self.opened_at and self.resolved_at:
            return (self.resolved_at - self.opened_at).total_seconds() / 60
        return None


class AppMeta(BaseModel):
    service: str
    display_name: str = ""
    owner_team: str = "Unassigned"
    criticality: int = 3  # 1 = most critical (tier 1) .. 4 = least
    language: str = ""
    log_format: str = ""
    upstream: list[str] = Field(default_factory=list)    # services that call this one
    downstream: list[str] = Field(default_factory=list)  # services this one calls
    runbook: str | None = None
    client: str = ""      # tenant / customer the application belongs to
    cloud: str = ""       # e.g. Azure, AWS, GCP, on-prem
    sme_group: str = ""   # who gets low-confidence incidents (defaults to owner_team)
    source: str = "local"


class Deployment(BaseModel):
    service: str
    version: str
    env: str | None = None
    time: datetime
    previous_version: str | None = None
    change_id: str | None = None
    source: str = "detected"  # "detected" from log versions, or "local" / "servicenow"


# ---------------------------------------------------------------------------
# Analysis output
# ---------------------------------------------------------------------------


class Hypothesis(BaseModel):
    cause: str
    likelihood: float = Field(ge=0, le=1)
    evidence: list[str] = Field(default_factory=list)  # ids such as "log:118", "KB-0213", "deploy:payments-api@2.3.1"


class ResolutionStep(BaseModel):
    step: int
    type: Literal["diagnostic", "change"]
    action: str
    source: str | None = None  # citation id

    @property
    def needs_approval(self) -> bool:
        return self.type == "change"


class ConfidenceSignals(BaseModel):
    retrieval: float = 0.0
    classifier: float = 0.0
    consistency: float = 0.0
    evidence: float = 0.0
    notes: dict[str, str] = Field(default_factory=dict)


class Confidence(BaseModel):
    score: float
    band: Literal["high", "medium", "low"]
    signals: ConfidenceSignals
    weakest: str = ""


class ResolutionGuide(BaseModel):
    """The structured guide the agent returns. Validated before it reaches the UI."""

    cluster_id: str
    category: str
    severity: str
    summary: str
    probable_root_cause: str | None = None
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=3)
    resolution_steps: list[ResolutionStep] = Field(default_factory=list)
    verification: str | None = None
    fix_rationale: list[str] = Field(default_factory=list)  # why these steps; each reason cites evidence ids
    impact_summary: str | None = None  # what happens if nothing is done (computed from the logs, not by the LLM)
    similar_incidents: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    confidence: Confidence | None = None
    escalate_to: str | None = None
    handoff_note: str | None = None
    generated_by: str = "evidence"  # "llm:<model>" or "evidence" (no LLM)
    created_at: datetime = Field(default_factory=utcnow)
    tokens: int = 0
