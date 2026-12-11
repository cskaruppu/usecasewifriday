"""Fast template classifier: k-nearest neighbours over TF-IDF of labelled templates.

kNN needs no training run, so a correction from an engineer is learned the moment it
is saved (the example is added and the index refitted in milliseconds). Keyword rules
back it up for templates far from every labelled example; when both are unsure the
engine asks the LLM, if one is configured.
"""

from __future__ import annotations

import csv
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer

from error_log_analyzer.models import CATEGORIES

RULES: list[tuple[str, str]] = [
    ("Database", r"deadlock|ORA-\d+|SQLSTATE|duplicate key|constraint|relation .* does not exist|lock wait|"
                 r"too many connections|database|\bdb\b|postgres|mysql|sql|jdbc|mongo"),
    ("Network / timeout", r"timed? ?out|timeout|connection (refused|reset)|ECONNRESET|ECONNREFUSED|EHOSTUNREACH|"
                          r"name resolution|gaierror|unreachable|broken pipe|socket"),
    ("Authentication / authorization", r"\b401\b|\b403\b|unauthori[sz]ed|forbidden|jwt|token (expired|invalid)|"
                                       r"signature verification|login failed|authenticat|permission denied for user|jwks"),
    ("Configuration", r"config|missing (key|setting|property)|KeyError: '[A-Z_]+'|environment variable|"
                      r"certificate has expired|CERT_HAS_EXPIRED|no such property|invalid setting"),
    ("Dependency / third-party API", r"\b429\b|\b502\b|\b503\b|\b504\b|upstream|third[- ]party|too many requests|"
                                     r"service unavailable|bad gateway|rate limit"),
    ("Resource", r"OutOfMemory|MemoryError|heap space|pool|exhaust|connection is not available|ENOSPC|no space left|"
                 r"disk|cpu|"
                 r"thread pool|GC (pause|overhead)|OOMKilled|memory limit|too many open files"),
    ("Code defect", r"NullPointer|TypeError|AttributeError|IndexError|undefined is not|cannot read propert|"
                    r"ClassCastException|IllegalState|AssertionError|unhandled|panic:|segmentation"),
    ("Data / validation", r"validation|invalid (input|format|value)|does not match pattern|schema|malformed|"
                          r"parse error|JSONDecodeError|NumberFormatException|required field"),
]
_RULES = [(cat, re.compile(rx, re.I)) for cat, rx in RULES]


@dataclass
class Prediction:
    category: str
    probability: float
    source: str  # "knn" | "rules" | "llm" | "learned"
    neighbours: list[tuple[str, str, float]] = field(default_factory=list)  # (template, category, similarity)
    rule_hits: list[str] = field(default_factory=list)


def rule_hits(text: str) -> list[str]:
    """Categories whose keywords appear, most distinct keyword matches first (ties keep the RULES order)."""
    scored = []
    for order, (cat, rx) in enumerate(_RULES):
        n = len({m.group(0).lower() for m in rx.finditer(text)})
        if n:
            scored.append((-n, order, cat))
    return [cat for _, _, cat in sorted(scored)]


class TemplateClassifier:
    def __init__(self, labelled_csv: Path | None = None, k: int = 7):
        self.k = k
        self._base: list[tuple[str, str]] = []
        self._learned: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        if labelled_csv and Path(labelled_csv).exists():
            with open(labelled_csv, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if row.get("template") and row.get("category") in CATEGORIES:
                        self._base.append((row["template"], row["category"]))
        self._fit()

    @property
    def size(self) -> int:
        return len(self._base) + len(self._learned)

    def _fit(self) -> None:
        examples = self._base + self._learned
        self._texts = [t for t, _ in examples]
        self._labels = [c for _, c in examples]
        if not examples:
            self._word = self._char = None
            return
        self._word = TfidfVectorizer(analyzer="word", ngram_range=(1, 2), token_pattern=r"[A-Za-z_][\w.$-]+|\d{3}",
                                     sublinear_tf=True, lowercase=True)
        self._char = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, lowercase=True)
        self._matrix = self._vectorise(self._texts, fit=True)

    def _vectorise(self, texts: list[str], fit: bool = False):
        if fit:
            w = self._word.fit_transform(texts)
            c = self._char.fit_transform(texts)
        else:
            w = self._word.transform(texts)
            c = self._char.transform(texts)
        m = hstack([w * 0.6, c * 0.4]).tocsr()
        norms = np.sqrt(m.multiply(m).sum(axis=1)).A1
        norms[norms == 0] = 1
        return m.multiply(1 / norms[:, None]).tocsr()

    def learn(self, template: str, category: str) -> None:
        if category not in CATEGORIES:
            raise ValueError(f"Unknown category {category!r}")
        with self._lock:
            self._learned.append((template, category))
            self._fit()

    def load_learned(self, rows: list[tuple[str, str]]) -> None:
        with self._lock:
            self._learned = [(t, c) for t, c in rows if c in CATEGORIES]
            self._fit()

    def predict(self, text: str) -> Prediction:
        hits = rule_hits(text)
        with self._lock:
            if not self._texts or self._word is None:
                if hits:
                    return Prediction(hits[0], 0.5, "rules", rule_hits=hits)
                return Prediction("Code defect", 0.2, "rules", rule_hits=hits)
            q = self._vectorise([text])
            sims = (self._matrix @ q.T).toarray().ravel()
            order = np.argsort(-sims)[: self.k]
            neighbours = [(self._texts[i], self._labels[i], float(sims[i])) for i in order]
            learned_start = len(self._base)
            exact = [(i, self._labels[i]) for i in order if sims[i] > 0.97]
        if exact:
            i, label = exact[0]
            return Prediction(label, min(0.99, float(sims[i])), "learned" if i >= learned_start else "knn",
                              neighbours, hits)
        votes: dict[str, float] = {}
        for _, cat, sim in neighbours:
            votes[cat] = votes.get(cat, 0.0) + max(sim, 0.0) ** 2
        total = sum(votes.values()) or 1.0
        best = max(votes, key=votes.get) if votes else (hits[0] if hits else "Code defect")
        share = votes.get(best, 0.0) / total
        closeness = neighbours[0][2] if neighbours else 0.0
        # Probability blends vote share with how close the nearest examples are.
        prob = share * min(1.0, 0.35 + closeness)
        source = "knn"
        if hits:
            if best in hits:
                prob = min(0.98, prob + 0.15)
            elif prob < 0.45:
                best, prob, source = hits[0], 0.5, "rules"
        return Prediction(best, round(float(prob), 3), source, neighbours, hits)
