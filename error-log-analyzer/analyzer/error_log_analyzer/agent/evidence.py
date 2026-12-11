"""Evidence pack and the evidence-mode reasoner.

The evidence pack is everything the agent may use, each item with a citation id:
log lines (``log:<id>``), KB passages (``KB-0213``), incidents (``INC-10234``) and
deployments (``deploy:payments-api@2.3.1``). Both reasoners (LLM and evidence mode)
answer only from it.

Evidence mode composes a guide without any LLM: the best-matching runbook supplies
cause and steps, deployments and cross-service traces supply hypotheses, and every
claim keeps its citation. It runs offline and is deterministic, which also makes it
the fallback when the LLM is down or returns an invalid answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from error_log_analyzer.models import AppMeta, Deployment, Hypothesis, Incident, KBArticle, ResolutionGuide, ResolutionStep
from error_log_analyzer.pipeline.classify import Prediction
from error_log_analyzer.pipeline.retrieve import Hit


@dataclass
class EvidenceLine:
    id: str
    ts: datetime
    level: str
    service: str
    source: str
    message: str
    stack: str | None = None
    cluster_id: str | None = None
    highlight: bool = False

    def render(self) -> str:
        text = f"[{self.id}] {self.ts:%Y-%m-%d %H:%M:%S} {self.level} {self.service} ({self.source}): {self.message}"
        if self.stack:
            text += "\n    " + "\n    ".join(self.stack.splitlines()[:6])
        return text


@dataclass
class Correlation:
    origin: str | None = None
    hops: list[dict[str, Any]] = field(default_factory=list)  # ordered by first error time in shared traces
    traces: int = 0
    platforms: list[str] = field(default_factory=list)
    method: str | None = None  # "trace", "time+dependency" or "trace+time"
    note: str = ""


@dataclass
class EvidencePack:
    cluster: dict[str, Any]
    prediction: Prediction
    samples: list[EvidenceLine]
    neighbours: list[EvidenceLine]
    app: AppMeta | None
    deployment: Deployment | None
    new_since_deploy: bool | None
    correlation: Correlation
    kb_hits: list[Hit]
    incident_hits: list[Hit]
    rollback_runbook: KBArticle | None = None
    injection: dict[str, Any] | None = None
    severity_detail: dict[str, Any] | None = None  # P1-P4 with the points per factor
    impact: dict[str, Any] | None = None  # what happens if nothing is done (Engine.impact)

    @property
    def service(self) -> str:
        return self.cluster["service"]

    @property
    def deploy_id(self) -> str | None:
        return f"deploy:{self.deployment.service}@{self.deployment.version}" if self.deployment else None

    def citation_ids(self) -> set[str]:
        ids = {ln.id for ln in self.samples + self.neighbours}
        ids |= {h.doc.id for h in self.kb_hits + self.incident_hits}
        if self.rollback_runbook:
            ids.add(self.rollback_runbook.id)
        if self.deploy_id:
            ids.add(self.deploy_id)
        for hop in self.correlation.hops:
            ids.update(hop.get("evidence", []))
        return ids

    @property
    def top_kb(self) -> Hit | None:
        return self.kb_hits[0] if self.kb_hits else None


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_CHANGE_PREFIX = re.compile(r"^\s*\[(change|human approval|approval)\]\s*", re.I)
_CHANGE_VERBS = re.compile(r"^\s*(restore|roll ?back|restart|increase|decrease|set|change|rotate|renew|scale|deploy|"
                           r"apply|update|replace|delete|purge|disable|enable|raise|lower|revert|re-?deploy|patch)\b",
                           re.I)


def step_type(text: str) -> tuple[str, str]:
    if _CHANGE_PREFIX.match(text):
        return "change", _CHANGE_PREFIX.sub("", text).strip()
    if _CHANGE_VERBS.match(text):
        return "change", text.strip()
    return "diagnostic", text.strip()


def first_sentences(text: str, n: int = 2, limit: int = 420) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=[.!?])\s+", text)
    out = " ".join(parts[:n]).strip()
    return out[:limit]


def readable_template(template: str) -> str:
    t = re.sub(r"<(NUM|HEX|UUID|TIMESTAMP|\*)>", "…", template)
    t = re.sub(r"(…\s*){2,}", "… ", t)
    return t.strip()


_KEYWORD_RE = re.compile(r"[A-Za-z_][\w.]{3,}")


def supporting_lines(pack: EvidencePack, article: KBArticle | None, limit: int = 4) -> list[EvidenceLine]:
    """Lines (cluster samples and neighbours) that best support an article or the cluster itself."""
    words: set[str] = set()
    if article:
        for s in article.signatures + article.tags + [article.title]:
            words |= {w.lower() for w in _KEYWORD_RE.findall(s)}
    words |= {w.lower() for w in _KEYWORD_RE.findall(pack.cluster.get("template", ""))}
    config_like = re.compile(r"\b\w+(=|:\s)\d+|configuration|settings|loaded|version|deployed|rollout|started", re.I)
    scored = []
    for ln in pack.neighbours + pack.samples:
        text = f"{ln.message} {ln.stack or ''}".lower()
        score = sum(1 for w in words if w in text)
        if ln.level in ("INFO", "DEBUG") and config_like.search(ln.message):
            score += 2  # configuration / startup lines are often the real clue
        if ln.cluster_id == pack.cluster["cluster_id"]:
            score += 1
        if score:
            scored.append((score, ln))
    scored.sort(key=lambda x: (-x[0], x[1].ts))
    out, seen = [], set()
    for _, ln in scored:
        if ln.id not in seen:
            out.append(ln)
            seen.add(ln.id)
        if len(out) >= limit:
            break
    return out


_GENERIC_DIAGNOSTICS = {
    "Database": ["Check database health, active sessions and lock waits for the affected tables.",
                 "Find the slowest and most frequent queries in the failing window."],
    "Network / timeout": ["Check latency and error rate of the called endpoint over the failing window.",
                          "Confirm DNS resolution and network reachability from the affected pods."],
    "Authentication / authorization": ["Check token issuer, signing keys and clock skew on the affected service.",
                                       "Confirm the failing requests share a client, tenant or credential."],
    "Configuration": ["Compare the running configuration with the previous release.",
                      "Check the deployment manifest and secrets for missing or renamed keys."],
    "Dependency / third-party API": ["Check the dependency's status page and its error rate in the window.",
                                     "Confirm retries and rate limits configured for the client."],
    "Resource": ["Check CPU, memory, disk and pool utilisation for the affected service.",
                 "Compare resource limits with the previous release."],
    "Code defect": ["Reproduce with the request in the cited trace and the inputs from the stack trace.",
                    "Diff the code path in the stack trace between the current and previous release."],
    "Data / validation": ["Group the failing requests by client or partner to find the data source.",
                          "Compare a failing payload with the validation rule named in the error."],
}


# ---------------------------------------------------------------------------
# reasoner
# ---------------------------------------------------------------------------


def _is_runbook(a: KBArticle) -> bool:
    return a.id.upper().startswith("RB-") or any(t.lower() in ("runbook", "rollback") for t in a.tags)


def compose_guide(pack: EvidencePack, severity: str) -> ResolutionGuide:
    c = pack.cluster
    service = pack.service
    top = pack.top_kb if pack.top_kb and pack.top_kb.relevance >= 0.5 else None
    article: KBArticle | None = top.doc.obj if top else None  # type: ignore[assignment]
    support = supporting_lines(pack, article)
    support_ids = [ln.id for ln in support]
    sample_id = pack.samples[0].id if pack.samples else None

    # -- hypotheses (weights normalised into likelihoods) --------------------
    cands: list[tuple[float, Hypothesis]] = []
    if article:
        ev = [article.id] + support_ids[:2]
        if pack.new_since_deploy and pack.deploy_id:
            ev.append(pack.deploy_id)
        cause = first_sentences(article.cause, 1) or article.title
        cands.append((top.relevance * 1.0, Hypothesis(cause=cause, likelihood=0, evidence=ev)))
    for hit in pack.kb_hits[1:3]:
        a: KBArticle = hit.doc.obj  # type: ignore[assignment]
        if _is_runbook(a):
            continue  # a runbook says what to do, not why it failed: it is cited by the steps instead
        if hit.relevance >= 0.35 and (not article or hit.doc.id != article.id):
            cands.append((hit.relevance * 0.5, Hypothesis(cause=first_sentences(a.cause, 1) or a.title,
                                                          likelihood=0, evidence=[a.id])))
            break
    if pack.incident_hits and pack.incident_hits[0].relevance >= 0.5:
        inc: Incident = pack.incident_hits[0].doc.obj  # type: ignore[assignment]
        if not article or article.id not in inc.kb_refs:
            cands.append((pack.incident_hits[0].relevance * 0.45,
                          Hypothesis(cause=f"Same failure as {inc.id}: {inc.title}", likelihood=0, evidence=[inc.id])))
    if pack.new_since_deploy and pack.deployment:
        d = pack.deployment
        w = 0.35 if article else 0.6
        ev = [pack.deploy_id] + ([sample_id] if sample_id else [])
        prev = f" (previous {d.previous_version})" if d.previous_version else ""
        cands.append((w, Hypothesis(cause=f"Change shipped in {service} {d.version}{prev}, deployed "
                                          f"{d.time:%Y-%m-%d %H:%M} UTC; the error first appeared after it",
                                    likelihood=0, evidence=ev)))
    corr = pack.correlation
    if corr.origin and corr.origin != service:
        origin_hop = next((h for h in corr.hops if h["service"] == corr.origin), None)
        ev = origin_hop.get("evidence", [])[:2] if origin_hop else []
        if corr.traces:
            cause, w = (f"Failure originates in {corr.origin}: it logs the first error in {corr.traces} shared traces; "
                        f"{service} is affected downstream of it"), 0.55
        else:
            cause, w = (f"Failure may originate in {corr.origin}: a dependency of {service} in the CMDB whose errors "
                        f"started first (no shared trace ids)"), 0.35
        cands.append((w, Hypothesis(cause=cause, likelihood=0, evidence=ev)))
    if not cands:
        exc = c.get("exception_type")
        cause = (f"{pack.prediction.category} issue: {exc} raised in {service}" if exc
                 else f"{pack.prediction.category} issue in {service}: {readable_template(c['template'])}")
        cands.append((0.3, Hypothesis(cause=cause, likelihood=0, evidence=[sample_id] if sample_id else [])))
    cands.sort(key=lambda x: x[0], reverse=True)
    cands = cands[:3]
    total = sum(w for w, _ in cands) or 1.0
    hypotheses = []
    for w, h in cands:
        h.likelihood = round(w / total, 2)
        h.evidence = [e for e in dict.fromkeys(h.evidence) if e]
        hypotheses.append(h)

    # -- root cause -----------------------------------------------------------
    root_cause = None
    if article:
        root_cause = first_sentences(article.cause, 2) or article.title
        if pack.new_since_deploy and pack.deployment:
            d = pack.deployment
            root_cause += (f" The errors started after {service} {d.version} was deployed at "
                           f"{d.time:%H:%M} UTC" + (f" (previous version {d.previous_version})." if d.previous_version else "."))
        if support:
            key = next((ln for ln in support if ln.level in ("INFO", "DEBUG", "WARN")), support[0])
            root_cause += f" Supporting line {key.id}: \"{key.message[:160]}\""
    elif corr.origin and corr.origin != service and corr.traces:
        root_cause = (f"{service} is failing because {corr.origin} fails first in the same requests "
                      f"({corr.traces} shared traces). Start with the {corr.origin} cluster.")

    # -- steps ----------------------------------------------------------------
    steps: list[ResolutionStep] = []
    diag: list[tuple[str, str | None]] = []
    change: list[tuple[str, str | None]] = []
    if article:
        for s in article.diagnostic_steps:
            diag.append((step_type(s)[1], article.id))
        for s in article.resolution_steps:
            kind, text = step_type(s)
            (change if kind == "change" else diag).append((text, article.id))
    else:
        for s in _GENERIC_DIAGNOSTICS.get(pack.prediction.category, _GENERIC_DIAGNOSTICS["Code defect"]):
            diag.append((s, None))
    if pack.new_since_deploy and pack.deployment and pack.deployment.previous_version:
        d = pack.deployment
        diag.append((f"Compare {service} {d.previous_version} and {d.version}: configuration, dependencies and "
                     f"the code path in the stack trace.", pack.deploy_id))
        if pack.rollback_runbook and article:
            change.append((f"If errors continue 15 minutes after the fix, roll back {service} to "
                           f"{d.previous_version} following {pack.rollback_runbook.id}.", pack.rollback_runbook.id))
    if corr.origin and corr.origin != service and not article:
        what = "these traces: it fails first" if corr.traces else "the same window: it started failing first"
        diag.insert(0, (f"Open the {corr.origin} errors for {what}.", None))
    n = 1
    for text, src in diag[:6]:
        steps.append(ResolutionStep(step=n, type="diagnostic", action=text, source=src))
        n += 1
    if article:  # change steps only when a runbook backs them
        for text, src in change[:4]:
            steps.append(ResolutionStep(step=n, type="change", action=text, source=src))
            n += 1

    verification = (first_sentences(article.verification, 2) if article and article.verification else
                    f"The error rate for {c['cluster_id']} returns to its pre-incident baseline within 15 minutes "
                    f"of the change and no new related templates appear.")

    summary = f"{service}: {readable_template(c['template'])[:110]}"
    if pack.new_since_deploy and pack.deployment:
        summary += f" (new since {pack.deployment.version})"

    similar = [h.doc.id for h in pack.incident_hits if h.relevance >= 0.5][:3]
    sources = list(dict.fromkeys([h.doc.id for h in pack.kb_hits if h.relevance >= 0.5][:3]
                                 + ([pack.rollback_runbook.id] if pack.rollback_runbook and article else [])))
    guide = ResolutionGuide(
        cluster_id=c["cluster_id"],
        category=pack.prediction.category,
        severity=severity,
        summary=summary,
        probable_root_cause=root_cause,
        hypotheses=hypotheses,
        resolution_steps=steps,
        verification=verification,
        similar_incidents=similar,
        sources=sources,
        impact_summary=pack.impact["summary"] if pack.impact else None,
        generated_by="evidence",
    )
    guide.fix_rationale = fix_rationale(pack, guide)
    return guide


def _cite(*ids: str | None) -> str:
    ids = [i for i in dict.fromkeys(ids) if i]
    return f" [{', '.join(ids)}]" if ids else ""


def fix_rationale(pack: EvidencePack, guide: ResolutionGuide, band: str | None = None) -> list[str]:
    """Why these steps and not others. Every reason names the evidence it rests on, in brackets."""
    service = pack.service
    corr = pack.correlation
    top = pack.top_kb if pack.top_kb and pack.top_kb.relevance >= 0.5 else None
    article: KBArticle | None = top.doc.obj if top else None  # type: ignore[assignment]
    sample_id = pack.samples[0].id if pack.samples else None
    diag = [s for s in guide.resolution_steps if s.type == "diagnostic"]
    change = [s for s in guide.resolution_steps if s.type == "change"]
    out: list[str] = []

    if article and top:
        how = ("its error signature appears word for word in these log lines" if top.signature else
               f"it is the closest match in the knowledge base (relevance {top.relevance:.2f})")
        out.append(f"The steps follow {article.id} ({article.title}) because {how}.{_cite(article.id, sample_id)}")
    if pack.new_since_deploy and pack.deployment:
        d = pack.deployment
        before = f"on {d.previous_version}" if d.previous_version else "before it"
        out.append(f"The errors began after {service} {d.version} was deployed at {d.time:%H:%M} UTC and never "
                   f"appeared {before}, so a change in that release is the prime suspect.{_cite(pack.deploy_id)}")
    for ln in supporting_lines(pack, article):
        if ln.level in ("INFO", "DEBUG") and ln.cluster_id != pack.cluster["cluster_id"]:
            out.append(f"Line {ln.id} logged at startup or deploy time supports the cause: "
                       f"\"{ln.message[:150]}\".{_cite(ln.id)}")
            break
    inc_hit = next((h for h in pack.incident_hits if h.relevance >= 0.5), None)
    if inc_hit:
        inc: Incident = inc_hit.doc.obj  # type: ignore[assignment]
        mins = f" and was resolved in {round(inc.minutes_to_resolve)} min" if inc.minutes_to_resolve else ""
        fixed = first_sentences(inc.resolution, 1, 200).rstrip(".")
        out.append(f"{inc.id} ({inc.title}) showed the same failure{mins}: {fixed}.{_cite(inc.id)}")
    others = [h["service"] for h in corr.hops if h["service"] != (corr.origin or service)]
    if corr.origin and corr.origin != service:
        hop = next((h for h in corr.hops if h["service"] == corr.origin), {})
        if corr.traces:
            why = f"it fails first in {corr.traces} requests that also failed here"
        else:
            why = "it is a dependency of this service in the CMDB and its errors started first (probable, not proven)"
        out.append(f"The fix targets {corr.origin}, not {service}: {why}. Changing {service} alone would not stop "
                   f"these errors.{_cite(*hop.get('evidence', [])[:2])}")
    elif corr.origin == service and others:
        hop = next((h for h in corr.hops if h["service"] == service), {})
        if corr.traces:
            out.append(f"{service} fails first in {corr.traces} shared requests; {', '.join(others)} fail after it, "
                       f"so fixing {service} should clear them too.{_cite(*hop.get('evidence', [])[:2])}")
        else:
            callers = [h for h in corr.hops if h.get("relation") == "caller"]
            if callers:
                out.append(f"{', '.join(h['service'] for h in callers)} depend on {service} (CMDB) and their errors started "
                           f"within minutes of it: most likely knock-on failures that clear when {service} is fixed "
                           f"(probable, not proven).{_cite(*hop.get('evidence', [])[:1], *callers[0].get('evidence', [])[:1])}")
    if diag and change:
        checks = f"{len(diag)} read-only check{'s come' if len(diag) > 1 else ' comes'}"
        steps = f"{len(change)} change step{'s need' if len(change) > 1 else ' needs'}"
        out.append(f"{checks} first to confirm the cause before anything is changed; the {steps} human approval "
                   f"through the normal change process.{_cite(change[0].source)}")
    rb = pack.rollback_runbook
    if rb and any(s.source == rb.id for s in change) and pack.deployment and pack.deployment.previous_version:
        out.append(f"Rolling back to {pack.deployment.previous_version} is the fallback, not the first step: the "
                   f"errors did not occur on that version, but a rollback also removes the rest of the release."
                   f"{_cite(rb.id, pack.deploy_id)}")
    if not change:
        reason = ("confidence is low" if band == "low" else
                  "no KB article or runbook matches closely enough" if not article else "the runbook has no change step")
        owner = pack.app.owner_team if pack.app else "the owning team"
        out.append(f"No change is proposed because {reason}: only read-only checks, and the case goes to {owner} "
                   f"with the evidence attached.{_cite(sample_id)}")
    return out[:7]


_ID_TAIL = r"(?![\w@-]|\.\w)"


def cited_ids(text: str, valid_ids: set[str]) -> set[str]:
    """Evidence ids that appear in a text as whole ids (log:1 does not match inside log:118)."""
    return {i for i in valid_ids if re.search(r"(?<![\w:@.-])" + re.escape(i) + _ID_TAIL, text)}


def source_agreement(pack: EvidencePack) -> tuple[float, str]:
    """Consistency without an LLM: do classifier, best KB match and best incident agree on the category?"""
    votes = [("classifier", pack.prediction.category)]
    if pack.top_kb and pack.top_kb.relevance >= 0.4:
        votes.append(("KB", pack.top_kb.doc.category))
    if pack.incident_hits and pack.incident_hits[0].relevance >= 0.4:
        votes.append(("incident", pack.incident_hits[0].doc.category))
    if len(votes) == 1:
        return 0.4, "Only the classifier has an opinion; no KB article or incident matched"
    agree = sum(1 for _, cat in votes[1:] if cat == votes[0][1])
    score = (1 + agree) / len(votes)
    names = ", ".join(n for n, _ in votes)
    return round(score, 2), f"{1 + agree} of {len(votes)} sources agree on the category ({names})"


def evidence_share(guide: ResolutionGuide, valid_ids: set[str]) -> tuple[float, str]:
    claims = 0
    cited = 0
    for h in guide.hypotheses:
        claims += 1
        if any(e in valid_ids for e in h.evidence):
            cited += 1
    for s in guide.resolution_steps:
        claims += 1
        if s.source and s.source in valid_ids:
            cited += 1
    if guide.probable_root_cause:
        claims += 1
        if any(i in guide.probable_root_cause for i in valid_ids):
            cited += 1
    if claims == 0:
        return 0.0, "No claims"
    return round(cited / claims, 2), f"{cited} of {claims} claims cite a log line, deployment, KB article or incident"


def handoff_note(pack: EvidencePack, guide: ResolutionGuide, score: float) -> str:
    c = pack.cluster
    d = pack.deployment
    owner = pack.app.owner_team if pack.app else "the owning team"
    sample = pack.samples[0] if pack.samples else None
    lines = [
        f"[Error Log Analyzer] {guide.summary}",
        "",
        f"Service:      {c['service']} {d.version if d else (c.get('first_version') or '')} "
        f"({sample.source if sample else 'n/a'}), owner: {owner}",
        f"Template:     {c['cluster_id']}, {c['count']} events since {c['first_seen_str']}"
        + (", new since deploy" if pack.new_since_deploy else ""),
        f"Error:        {readable_template(c['template'])[:160]}",
    ]
    if sample and sample.stack:
        for ln in sample.stack.splitlines()[:4]:
            lines.append(f"              {ln.strip()[:150]}")
    if guide.hypotheses:
        lines.append(f"Suspected:    {guide.hypotheses[0].cause[:200]}")
    trace_ids = list(dict.fromkeys(t for t in pack.cluster.get("trace_ids", []) if t))[:3]
    if trace_ids:
        lines.append(f"Trace IDs:    {', '.join(trace_ids)}")
    if pack.correlation.hops:
        chain = " -> ".join(h["service"] for h in pack.correlation.hops)
        how = "trace path" if pack.correlation.traces else "probable path, by dependency map and timing"
        lines.append(f"Correlation:  {chain} (origin: {pack.correlation.origin}; {how})")
    sd = pack.severity_detail
    if sd:
        why = ", ".join(f"{r['factor'].lower()} {r['value']} (+{r['points']:g})" for r in sd["reasons"] if r["points"])
        lines.append(f"Severity:     {sd['severity']} {sd.get('label', '')} = {sd['points']:g} points: {why}")
    if pack.impact:
        lines.append(f"If not fixed: {pack.impact['summary']}")
    for i, r in enumerate(guide.fix_rationale[:3]):
        lines.append(f"{'Why this fix: ' if i == 0 else '              '}{r}")
    lines.append(f"Confidence:   {score:.2f} ({guide.confidence.band if guide.confidence else 'n/a'})"
                 + ("" if pack.kb_hits else ", no matching KB article"))
    return "\n".join(lines)
