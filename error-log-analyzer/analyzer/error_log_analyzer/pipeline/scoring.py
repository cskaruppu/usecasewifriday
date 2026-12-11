"""Severity, priority and the composite confidence score."""

from __future__ import annotations

import math

from error_log_analyzer.models import Confidence, ConfidenceSignals

# ---------------------------------------------------------------------------
# Severity and priority
# ---------------------------------------------------------------------------

_LEVEL_POINTS = {"FATAL": 3.0, "ERROR": 2.0, "WARN": 1.0}
_CRIT_POINTS = {1: 1.5, 2: 1.0, 3: 0.5, 4: 0.0}
SEVERITY_WEIGHT = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}


SEVERITY_THRESHOLDS = {"P1": 5.5, "P2": 4.0, "P3": 2.5}
SEVERITY_LABELS = {"P1": "Critical", "P2": "High", "P3": "Medium", "P4": "Low"}


def _rate_points(rate_per_min: float) -> float:
    if rate_per_min >= 50:
        return 1.5
    if rate_per_min >= 10:
        return 1.0
    if rate_per_min >= 1:
        return 0.5
    return 0.0


def severity_explained(level: str, criticality: int, rate_per_min: float, new_since_deploy: bool, *,
                       app_name: str | None = None, deploy_label: str | None = None) -> dict:
    """The P1-P4 severity with the points each factor contributed, so the UI can say why."""
    reasons = [
        {"factor": "Log level", "value": level, "points": _LEVEL_POINTS.get(level, 0.5)},
        {"factor": "Application tier",
         "value": f"tier {criticality}" + (f" ({app_name})" if app_name else "") if criticality in _CRIT_POINTS
         else "not in the CMDB", "points": _CRIT_POINTS.get(criticality, 0.5)},
        {"factor": "Error rate, last 15 minutes", "value": f"{rate_per_min:.1f}/min", "points": _rate_points(rate_per_min)},
        {"factor": "New since deploy", "value": deploy_label or "yes" if new_since_deploy else "no",
         "points": 1.0 if new_since_deploy else 0.0},
    ]
    points = round(sum(r["points"] for r in reasons), 2)
    sev = next((p for p, t in SEVERITY_THRESHOLDS.items() if points >= t), "P4")
    return {"severity": sev, "label": SEVERITY_LABELS[sev], "points": points, "reasons": reasons,
            "thresholds": dict(SEVERITY_THRESHOLDS)}


def severity(level: str, criticality: int, rate_per_min: float, new_since_deploy: bool) -> str:
    return severity_explained(level, criticality, rate_per_min, new_since_deploy)["severity"]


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
