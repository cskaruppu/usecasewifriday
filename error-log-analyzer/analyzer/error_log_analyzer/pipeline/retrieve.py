"""Hybrid retrieval over KB articles, runbooks and resolved incidents.

Three rankers are fused with reciprocal rank fusion:
- BM25 keyword match: error codes and class names (ORA-00060, CERT_HAS_EXPIRED,
  NullPointerException) need exact tokens.
- TF-IDF vector similarity (word + character n-grams): tolerant of wording and
  partial tokens.
- Error-signature match: KB articles list the error strings they cover; a verbatim
  hit is the strongest evidence a runbook applies.
Results are filtered and boosted by application and predicted category.
A dense embedding model can be added as a fourth ranker (see ``extra_rankers``).
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Callable, Literal

import numpy as np
from rank_bm25 import BM25Okapi
from sklearn.feature_extraction.text import TfidfVectorizer

from error_log_analyzer.models import Incident, KBArticle

_TOKEN_RE = re.compile(r"[A-Za-z_][\w$]*(?:[.-][\w$]+)*|\d{3,}")
_PLACEHOLDER_RE = re.compile(r"<[A-Z_]+>|<\*>")
_STOP = {"the", "a", "an", "of", "to", "in", "for", "on", "and", "or", "is", "at", "by", "with", "from", "after",
         "was", "be", "this", "that", "it", "as", "are", "not"}


def tokenize(text: str) -> list[str]:
    text = _PLACEHOLDER_RE.sub(" ", text)
    out = []
    for tok in _TOKEN_RE.findall(text):
        low = tok.lower()
        if low in _STOP or len(low) < 2:
            continue
        out.append(low)
        if "." in low or "-" in low:  # also index the parts of dotted/hyphenated names
            out.extend(p for p in re.split(r"[.-]", low) if len(p) > 2 and p not in _STOP)
    return out


@dataclass
class Doc:
    id: str
    kind: Literal["kb", "incident"]
    title: str
    text: str
    category: str
    apps: list[str]
    signatures: list[str]
    obj: KBArticle | Incident


@dataclass
class Hit:
    doc: Doc
    score: float          # fused rank score (for ordering)
    relevance: float      # 0..1 relevance estimate used by the confidence score
    signature: str | None = None
    reasons: list[str] = field(default_factory=list)


class KnowledgeIndex:
    def __init__(self, articles: list[KBArticle], incidents: list[Incident],
                 extra_rankers: list[Callable[[str, list[Doc]], list[float]]] | None = None):
        self._lock = threading.Lock()
        self.extra_rankers = extra_rankers or []
        self.rebuild(articles, incidents)

    def rebuild(self, articles: list[KBArticle], incidents: list[Incident]) -> None:
        docs: list[Doc] = []
        for a in articles:
            text = "\n".join([a.title, " ".join(a.signatures), a.symptoms, a.cause, " ".join(a.tags),
                              " ".join(a.diagnostic_steps), " ".join(a.resolution_steps)])
            docs.append(Doc(a.id, "kb", a.title, text, a.category, a.apps, a.signatures, a))
        for i in incidents:
            text = "\n".join([i.title, i.error_signature, i.description, i.resolution])
            sigs = [i.error_signature] if i.error_signature else []
            docs.append(Doc(i.id, "incident", i.title, text, i.category, [i.service] if i.service else [], sigs, i))
        with self._lock:
            self.docs = docs
            self.articles = {a.id: a for a in articles}
            self.incidents = {i.id: i for i in incidents}
            if docs:
                self._bm25 = BM25Okapi([tokenize(d.text) or ["_"] for d in docs])
                self._word = TfidfVectorizer(analyzer="word", token_pattern=r"[A-Za-z_][\w.$-]+|\d{3,}",
                                             sublinear_tf=True, ngram_range=(1, 2))
                self._char = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
                texts = [d.text for d in docs]
                self._wm = self._word.fit_transform(texts)
                self._cm = self._char.fit_transform(texts)

    @staticmethod
    def _signature_hit(signatures: list[str], query: str) -> str | None:
        """Longest signature found verbatim in the text, on word boundaries.

        A signature that starts or ends with a letter or digit must not continue a longer word:
        ``EACCES`` matches "EACCES: permission denied" but not "DirectMethodHandleAccessor".
        """
        q = query.lower()
        best = None
        for sig in signatures:
            s = sig.strip().lower()
            if len(s) < 6 or (best is not None and len(s) <= len(best)):
                continue
            head = r"(?<![a-z0-9_])" if s[0].isalnum() or s[0] == "_" else ""
            tail = r"(?![a-z0-9_])" if s[-1].isalnum() or s[-1] == "_" else ""
            if re.search(head + re.escape(s) + tail, q):
                best = sig
        return best

    def search(self, query: str, *, service: str | None = None, category: str | None = None,
               kinds: tuple[str, ...] = ("kb", "incident"), top_k: int = 5,
               signature_text: str | None = None) -> list[Hit]:
        """``query`` drives the rankers; ``signature_text`` (raw messages, stack) is checked for signatures."""
        with self._lock:
            if not self.docs:
                return []
            n = len(self.docs)
            bm = np.array(self._bm25.get_scores(tokenize(query) or ["_"]))
            qw = self._word.transform([query])
            qc = self._char.transform([query])
            cos = 0.6 * (self._wm @ qw.T).toarray().ravel() + 0.4 * (self._cm @ qc.T).toarray().ravel()
            extra = [np.array(r(query, self.docs)) for r in self.extra_rankers]
            docs = list(self.docs)
        sig_source = f"{query}\n{signature_text or ''}"
        rankings = [np.argsort(-bm), np.argsort(-cos)] + [np.argsort(-e) for e in extra]
        fused = np.zeros(n)
        for order in rankings:
            for rank, idx in enumerate(order):
                fused[idx] += 1.0 / (60 + rank)
        hits: list[Hit] = []
        for idx, doc in enumerate(docs):
            if doc.kind not in kinds:
                continue
            reasons = []
            sig = self._signature_hit(doc.signatures, sig_source)
            score = fused[idx]
            if sig:
                score += 0.05
                reasons.append("signature")
            if service and doc.apps:
                if service in doc.apps:
                    score += 0.01
                    reasons.append("app")
                else:
                    score -= 0.02
            if category and doc.category == category:
                score += 0.008
                reasons.append("category")
            c = float(cos[idx])
            if sig:
                relevance = min(1.0, 0.85 + 0.15 * min(1.0, c * 2))
            else:
                relevance = min(0.7, c * 1.4)
            if service and doc.apps and service not in doc.apps:
                relevance *= 0.6
            if bm[idx] <= 0 and c < 0.05 and not sig:
                continue
            hits.append(Hit(doc, float(score), round(relevance, 3), sig, reasons))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]

    def search_text(self, query: str, top_k: int = 8, kinds: tuple[str, ...] = ("kb", "incident")) -> list[Hit]:
        return self.search(query, kinds=kinds, top_k=top_k, signature_text=query)
