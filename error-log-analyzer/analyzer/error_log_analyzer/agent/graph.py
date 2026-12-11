"""The root-cause agent as a LangGraph state machine.

gather -> reason -> validate -(retry once)-> consistency -> score

* gather: build the evidence pack through the context tools (app metadata, recent
  deployments, neighbouring lines, cross-source trace correlation, KB and incident search).
* reason: the LLM writes a guide as JSON; without an LLM, evidence mode composes it.
* validate: Pydantic schema plus citation checks; one retry with the error, then
  fall back to evidence mode so the engineer always gets a guide.
* consistency: extra LLM samples are drawn only for borderline scores (cost control).
* score: the composite confidence score decides high / medium / low, and low
  escalates to the owner team with a developer handoff note.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError
from sklearn.feature_extraction.text import TfidfVectorizer

from error_log_analyzer.agent.evidence import (EvidencePack, cited_ids, compose_guide, evidence_share, fix_rationale,
                                               handoff_note, source_agreement)
from error_log_analyzer.agent.llm import LLMError, extract_json
from error_log_analyzer.agent.prompts import CONSISTENCY_PROMPT, RCA_SYSTEM, rca_user_prompt
from error_log_analyzer.models import CATEGORIES, ConfidenceSignals, ResolutionGuide
from error_log_analyzer.pipeline.scoring import confidence

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine


class RCAState(TypedDict, total=False):
    cluster_id: str
    severity: str
    pack: EvidencePack
    draft: dict[str, Any] | None
    guide: ResolutionGuide | None
    error: str | None
    attempts: int
    tokens: int
    consistency: tuple[float, str] | None
    fallback_reason: str | None
    model: str | None          # the model tier that wrote the draft
    privilege: str | None


_TYPE_RE = re.compile(r"change|approval|human", re.I)


def _normalise_draft(draft: dict[str, Any], pack: EvidencePack, severity: str, model: str,
                     valid_ids: set[str]) -> ResolutionGuide:
    cat = draft.get("category") or pack.prediction.category
    if cat not in CATEGORIES:
        match = next((c for c in CATEGORIES if c.split(" ")[0].lower() in str(cat).lower()), None)
        cat = match or pack.prediction.category
    hyps = []
    for h in (draft.get("hypotheses") or [])[:3]:
        ev = [str(e) for e in (h.get("evidence") or []) if str(e) in valid_ids]
        hyps.append({"cause": str(h.get("cause", ""))[:400], "likelihood": float(h.get("likelihood", 0) or 0),
                     "evidence": ev})
    total = sum(h["likelihood"] for h in hyps) or 1.0
    for h in hyps:
        h["likelihood"] = round(min(1.0, h["likelihood"] / total), 2)
    steps = []
    raw_steps = draft.get("resolution_steps") or []
    diag = [s for s in raw_steps if not _TYPE_RE.search(str(s.get("type", "")))]
    change = [s for s in raw_steps if _TYPE_RE.search(str(s.get("type", "")))]
    for i, s in enumerate(diag + change, 1):  # diagnostics always first
        src = s.get("source")
        steps.append({"step": i, "type": "change" if s in change else "diagnostic",
                      "action": str(s.get("action", ""))[:500], "source": src if src in valid_ids else None})
    return ResolutionGuide.model_validate({
        "cluster_id": pack.cluster["cluster_id"],
        "category": cat,
        "severity": severity,
        "summary": str(draft.get("summary") or pack.cluster["template"])[:200],
        "probable_root_cause": draft.get("probable_root_cause"),
        "hypotheses": hyps,
        "resolution_steps": steps,
        "verification": draft.get("verification"),
        # a reason counts only if it names real evidence; uncited reasons are dropped, not shown
        "fix_rationale": [str(r)[:400] for r in (draft.get("fix_rationale") or [])[:6]
                          if isinstance(r, str) and cited_ids(r, valid_ids)],
        "similar_incidents": [i for i in (draft.get("similar_incidents") or []) if i in valid_ids],
        "sources": [s for s in (draft.get("sources") or []) if s in valid_ids],
        "generated_by": f"llm:{model}",
    })


class RCAAgent:
    def __init__(self, engine: "Engine"):
        self.engine = engine
        self.llm = engine.llm
        g = StateGraph(RCAState)
        g.add_node("gather", self.gather)
        g.add_node("reason", self.reason)
        g.add_node("validate", self.validate)
        g.add_node("consistency", self.consistency)
        g.add_node("score", self.score)
        g.add_edge(START, "gather")
        g.add_edge("gather", "reason")
        g.add_edge("reason", "validate")
        g.add_conditional_edges("validate", self._after_validate, {"retry": "reason", "ok": "consistency"})
        g.add_edge("consistency", "score")
        g.add_edge("score", END)
        self.graph = g.compile()

    # -- nodes ----------------------------------------------------------------

    def gather(self, state: RCAState) -> RCAState:
        pack, severity = self.engine.build_evidence(state["cluster_id"])
        return {"pack": pack, "severity": severity, "attempts": 0, "tokens": 0, "error": None}

    def reason(self, state: RCAState) -> RCAState:
        pack = state["pack"]
        attempts = state.get("attempts", 0) + 1
        if not self.llm.available:
            return {"guide": compose_guide(pack, state["severity"]), "draft": None, "attempts": attempts}
        messages = [{"role": "system", "content": RCA_SYSTEM},
                    {"role": "user", "content": rca_user_prompt(pack, state["severity"])}]
        if state.get("error"):
            messages.append({"role": "user", "content": f"Your previous reply was invalid: {state['error']}. "
                                                        "Reply again with one valid JSON object only."})
        try:
            reply = self.llm.complete(messages, purpose="rca", cluster_id=pack.cluster["cluster_id"], json_mode=True)
            draft = extract_json(reply.text)
            return {"draft": draft, "guide": None, "attempts": attempts, "model": reply.model or self.llm.label,
                    "privilege": reply.privilege, "tokens": state.get("tokens", 0) + reply.tokens}
        except (LLMError, ValueError) as exc:
            return {"draft": None, "guide": None, "attempts": attempts, "error": str(exc)[:300]}

    def validate(self, state: RCAState) -> RCAState:
        pack = state["pack"]
        if state.get("guide") is not None:
            return {"error": None}
        draft = state.get("draft")
        if draft is not None:
            try:
                guide = _normalise_draft(draft, pack, state["severity"], state.get("model") or self.llm.label,
                                         pack.citation_ids())
                if not guide.hypotheses:
                    raise ValueError("no hypotheses")
                return {"guide": guide, "error": None}
            except (ValidationError, ValueError, TypeError) as exc:
                err = str(exc)[:300]
        else:
            err = state.get("error") or "empty reply"
        if state.get("attempts", 0) < 2:
            return {"error": err}
        guide = compose_guide(pack, state["severity"])  # always give the engineer a guide
        guide.generated_by = "evidence (LLM fallback)"
        return {"guide": guide, "error": None, "fallback_reason": err}

    def _after_validate(self, state: RCAState) -> str:
        return "ok" if state.get("guide") is not None else "retry"

    def consistency(self, state: RCAState) -> RCAState:
        pack, guide = state["pack"], state["guide"]
        agreement = source_agreement(pack)
        cfg = self.engine.settings.llm
        if not (self.llm.available and guide.generated_by.startswith("llm") and cfg.consistency_samples > 1):
            return {"consistency": agreement}
        # Only spend extra calls when the answer is borderline.
        prelim = self._signals(pack, guide, agreement)
        prelim_score = confidence(prelim, self.engine.settings.engine.weights).score
        if not 0.45 <= prelim_score <= 0.80:
            return {"consistency": agreement}
        main = guide.probable_root_cause or (guide.hypotheses[0].cause if guide.hypotheses else "")
        answers, tokens = [], 0
        for _ in range(cfg.consistency_samples - 1):
            try:
                reply = self.llm.complete(
                    [{"role": "system", "content": RCA_SYSTEM},
                     {"role": "user", "content": rca_user_prompt(pack, state["severity"]) + "\n\n" + CONSISTENCY_PROMPT}],
                    purpose="consistency", cluster_id=pack.cluster["cluster_id"], temperature=0.8, max_tokens=150)
                answers.append(reply.text)
                tokens += reply.tokens
            except LLMError:
                break
        if not answers:
            return {"consistency": agreement}
        texts = [main] + answers
        m = TfidfVectorizer().fit_transform(texts)
        sims = (m[1:] @ m[0].T).toarray().ravel()
        ids_main = set(re.findall(r"(?:log:\d+|KB-\d+|RB-\d+|INC-\d+|deploy:\S+)", main))
        agree = sum(1 for a, s in zip(answers, sims)
                    if s >= 0.3 or ids_main & set(re.findall(r"(?:log:\d+|KB-\d+|RB-\d+|INC-\d+|deploy:\S+)", a)))
        value = round((1 + agree) / (1 + len(answers)), 2)
        return {"consistency": (value, f"{1 + agree} of {1 + len(answers)} sampled answers agree on the root cause"),
                "tokens": state.get("tokens", 0) + tokens}

    def _signals(self, pack: EvidencePack, guide: ResolutionGuide, consistency: tuple[float, str]) -> ConfidenceSignals:
        if pack.top_kb:
            retrieval, rnote = pack.top_kb.relevance, f"Best match {pack.top_kb.doc.id} ({pack.top_kb.doc.title[:60]})"
        elif pack.incident_hits:
            retrieval = round(pack.incident_hits[0].relevance * 0.8, 2)
            rnote = f"No KB article; best incident {pack.incident_hits[0].doc.id}"
        else:
            retrieval, rnote = 0.1, "No KB article or incident above the relevance threshold"
        ev, enote = evidence_share(guide, pack.citation_ids())
        p = pack.prediction
        return ConfidenceSignals(
            retrieval=retrieval, classifier=p.probability, consistency=consistency[0], evidence=ev,
            notes={"retrieval": rnote,
                   "classifier": f"{p.source} probability for {p.category}",
                   "consistency": consistency[1], "evidence": enote})

    def score(self, state: RCAState) -> RCAState:
        pack, guide = state["pack"], state["guide"]
        signals = self._signals(pack, guide, state.get("consistency") or source_agreement(pack))
        w = self.engine.settings.engine
        conf = confidence(signals, w.weights, w.high_threshold, w.medium_threshold)
        if state.get("privilege") == "minimal" and guide.generated_by.startswith("llm") and conf.band == "high":
            # a minimal-privilege model (the local fallback) never sends a guide straight to "act"
            conf.band = "medium"
            conf.score = min(conf.score, round(w.high_threshold - 0.01, 2))
            conf.weakest = (conf.weakest + "; " if conf.weakest else "") + \
                f"written by the minimal-privilege fallback model {state.get('model')}: verify before acting"
        guide.confidence = conf
        guide.tokens = state.get("tokens", 0)
        if conf.band == "low":
            guide.escalate_to = pack.app.owner_team if pack.app else "Owning development team"
            if guide.probable_root_cause and not pack.top_kb:
                guide.probable_root_cause = None  # low confidence: hypotheses only
            guide.resolution_steps = [s for s in guide.resolution_steps if s.type == "diagnostic"]
        # the reasons must describe the final steps: recompute unless the LLM gave cited reasons for steps it kept
        if conf.band == "low" or not guide.generated_by.startswith("llm") or not guide.fix_rationale:
            guide.fix_rationale = fix_rationale(pack, guide, conf.band)
        guide.impact_summary = pack.impact["summary"] if pack.impact else None  # computed, never from the LLM
        guide.handoff_note = handoff_note(pack, guide, conf.score)
        return {"guide": guide}

    # -- entry point ----------------------------------------------------------

    def run(self, cluster_id: str) -> tuple[ResolutionGuide, EvidencePack, str | None]:
        out = self.graph.invoke({"cluster_id": cluster_id})
        return out["guide"], out["pack"], out.get("fallback_reason")
