"""PII and secret masking, applied before anything is stored, embedded, shown or sent to an LLM.

Regex rules cover emails, IP addresses, JWTs and bearer/basic tokens, cloud keys,
``password=...``-style secrets, payment card numbers (Luhn-checked) and IBANs.
Microsoft Presidio is used on top when it is installed and enabled, to catch
person names and phone numbers.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from error_log_analyzer.models import LogEvent


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _card(m: re.Match[str]) -> str | None:
    digits = re.sub(r"\D", "", m.group(0))
    if 13 <= len(digits) <= 19 and digits[0] in "23456" and _luhn_ok(digits):
        return "<CREDIT_CARD>"
    return None


def _ipv4(m: re.Match[str]) -> str | None:
    return "<IP>" if all(0 <= int(p) <= 255 for p in m.group(0).split(".")) else None


@dataclass
class Rule:
    entity: str
    pattern: re.Pattern[str]
    replace: str | Callable[[re.Match[str]], str | None]


SECRET_KEYS = r"(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|client[_-]?secret|private[_-]?key|auth[_-]?token)"

RULES: list[Rule] = [
    Rule("TOKEN", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"), "<TOKEN>"),
    Rule("TOKEN", re.compile(r"(?i)\b(bearer)\s+[\w\-.=~+/]{8,}"), lambda m: f"{m.group(1)} <TOKEN>"),
    Rule("TOKEN", re.compile(r"(?i)\b(basic)\s+[A-Za-z0-9+/]{12,}={0,2}"), lambda m: f"{m.group(1)} <TOKEN>"),
    Rule("SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "<SECRET>"),
    Rule("SECRET", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b"), "<SECRET>"),
    Rule("SECRET", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "<SECRET>"),
    Rule("SECRET", re.compile(rf"(?i)(\b{SECRET_KEYS}\b[\"']?\s*[=:]\s*[\"']?)([^\s\"',;&}}]+)"),
         lambda m: f"{m.group(1)}<SECRET>"),
    Rule("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "<EMAIL>"),
    Rule("CREDIT_CARD", re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), _card),
    Rule("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b"), "<IBAN>"),
    Rule("IP", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), _ipv4),
]


@dataclass
class MaskResult:
    counts: Counter[str] = field(default_factory=Counter)

    def add(self, other: "MaskResult") -> None:
        self.counts.update(other.counts)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


class Masker:
    def __init__(self, mask_ips: bool = True, use_presidio: bool = False, presidio_entities: list[str] | None = None):
        self.rules = [r for r in RULES if mask_ips or r.entity != "IP"]
        self._presidio = None
        self.presidio_entities = presidio_entities or ["PERSON", "PHONE_NUMBER"]
        if use_presidio:
            try:  # optional dependency
                from presidio_analyzer import AnalyzerEngine  # type: ignore

                self._presidio = AnalyzerEngine()
            except Exception:  # noqa: BLE001 - fall back to regex only
                self._presidio = None

    @property
    def presidio_enabled(self) -> bool:
        return self._presidio is not None

    def mask_text(self, text: str | None, result: MaskResult | None = None) -> str | None:
        if not text:
            return text
        result = result if result is not None else MaskResult()
        for rule in self.rules:
            def sub(m: re.Match[str], rule: Rule = rule) -> str:
                rep = rule.replace(m) if callable(rule.replace) else rule.replace
                if rep is None:
                    return m.group(0)
                result.counts[rule.entity] += 1
                return rep
            text = rule.pattern.sub(sub, text)
        if self._presidio is not None:
            text = self._presidio_mask(text, result)
        return text

    def _presidio_mask(self, text: str, result: MaskResult) -> str:
        findings = self._presidio.analyze(text=text, entities=self.presidio_entities, language="en")
        for f in sorted(findings, key=lambda f: f.start, reverse=True):
            if f.score < 0.6:
                continue
            span = text[f.start:f.end]
            if span.startswith("<") and span.endswith(">"):
                continue
            result.counts[f.entity_type] += 1
            text = f"{text[:f.start]}<{f.entity_type}>{text[f.end:]}"
        return text

    def _mask_value(self, value: Any, result: MaskResult) -> Any:
        if isinstance(value, str):
            return self.mask_text(value, result)
        if isinstance(value, dict):
            return {k: self._mask_value(v, result) for k, v in value.items()}
        if isinstance(value, list):
            return [self._mask_value(v, result) for v in value]
        return value

    def mask_event(self, event: LogEvent, result: MaskResult | None = None) -> LogEvent:
        """Mask in place and return the event."""
        result = result if result is not None else MaskResult()
        event.message = self.mask_text(event.message, result) or ""
        event.stack_trace = self.mask_text(event.stack_trace, result)
        event.raw = self.mask_text(event.raw, MaskResult())  # same values as message; don't double count
        event.attributes = self._mask_value(event.attributes, result)
        return event
