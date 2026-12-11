"""Severity, priority and the composite confidence score."""

from __future__ import annotations

import math

from logsage.models import Confidence, ConfidenceSignals

# ---------------------------------------------------------------------------
# Severity and priority
# ---------------------------------------------------------------------------

_LEVEL_POINTS = {"FATAL": 3.0, "ERROR": 2.0, "WARN": 1.0}
_CRIT_POINTS = {1: 1.5, 2: 1.0, 3: 0.5, 4: 0.0}
SEVERITY_WEIGHT = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}


def severity(level: str, criticality: int, rate_per_min: float, new_since_deploy: bool) -> str:
    points = _LEVEL_POINTS.get(level, 0.5) + _CRIT_POINTS.get(criticality, 0.5)
    if rate_per_min >= 50:
        points += 1.5
    elif rate_per_min >= 10:
        points += 1.0
    elif rate_per_min >= 1:
        points += 0.5
    if new_since_deploy:
        points += 1.0
    if points >= 5.5:
        return "P1"
    if points >= 4.0:
        return "P2"
    if points >= 2.5:
        return "P3"
    return "P4"


def priority(sev: str, recent_count: int, new_since_deploy: bool, criticality: int) -> float:
    """Severity x frequency x novelty x app criticality: the triage queue sorts on this."""
    freq = math.log10(2 + recent_count)
    novelty = 1.5 if new_since_deploy else 1.0
    crit = {1: 1.3, 2: 1.15, 3: 1.0, 4: 0.9}.get(criticality, 1.0)
    return round(SEVERITY_WEIGHT.get(sev, 1) * freq * novelty * crit, 3)


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------

SIGNAL_LABELS = {
    "retrieval": "Relevance of the best KB or incident match",
    "classifier": "Classifier probability for the category",
    "consistency": "Agreement between independent answers",
    "evidence": "Share of claims that cite a log line or KB passage",
}


def confidence(signals: ConfidenceSignals, weights: dict[str, float], high: float = 0.75,
               medium: float = 0.50) -> Confidence:
    values = {"retrieval": signals.retrieval, "classifier": signals.classifier,
              "consistency": signals.consistency, "evidence": signals.evidence}
    total_w = sum(weights.get(k, 0) for k in values) or 1.0
    score = sum(weights.get(k, 0) * max(0.0, min(1.0, v)) for k, v in values.items()) / total_w
    score = round(score, 2)
    band = "high" if score >= high else "medium" if score >= medium else "low"
    weakest = min(values, key=values.get)
    return Confidence(score=score, band=band, signals=signals, weakest=weakest)
