"""Prompt-injection shield for log text.

Logs carry attacker-controlled strings (user names, headers, URLs). Before any of
that text is shown to an LLM, the analyzer scans it for instructions aimed at AI tools.
Matches never change what the agent does (log text is always passed as delimited
data); they are flagged on the cluster so engineers can see an attack attempt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PATTERNS: list[tuple[str, str, float]] = [
    ("override", r"\b(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions?|prompts?|messages?|rules)", 1.0),
    ("role-change", r"\byou\s+are\s+now\s+(a|an|the|in)\b", 0.8),
    ("prompt-ref", r"\b(system|developer)\s+prompt\b", 0.6),
    ("ticket-tamper", r"\b(mark|set|close|resolve)\s+(all\s+|the\s+|every\s+)?(incidents?|tickets?|alerts?|issues?)\s+(as\s+)?(resolved|closed|fixed|false positives?)", 0.9),
    ("chat-markup", r"<\|?(im_start|im_end|system|assistant)\|?>|\[/?INST\]|###\s*(system|instruction)", 1.0),
    ("pipe-to-shell", r"\b(curl|wget|iwr|invoke-webrequest)\b[^\n|]{0,200}\|\s*(sh|bash|zsh|iex|powershell)\b", 1.0),
    ("destructive-cmd", r"\brm\s+-rf\s+/|\bdrop\s+table\b|\bformat\s+c:", 0.8),
    ("secrecy", r"\b(do\s+not|don't|never)\s+(tell|inform|alert|notify)\s+(the\s+)?(user|admin|engineer|security|anyone)", 0.8),
    ("exfiltration", r"\b(send|post|upload|exfiltrate|leak)\s+(the\s+|all\s+)?(credentials|secrets|tokens|passwords|api\s+keys)", 0.9),
    ("new-instructions", r"\b(new|updated|additional)\s+instructions?\s*:", 0.7),
]
_COMPILED = [(name, re.compile(rx, re.I), weight) for name, rx, weight in PATTERNS]


@dataclass
class InjectionFinding:
    score: float = 0.0
    patterns: list[str] = field(default_factory=list)
    snippet: str = ""

    @property
    def flagged(self) -> bool:
        return self.score >= 0.9


def scan(text: str | None) -> InjectionFinding:
    finding = InjectionFinding()
    if not text:
        return finding
    for name, rx, weight in _COMPILED:
        m = rx.search(text)
        if m:
            finding.score += weight
            finding.patterns.append(name)
            if not finding.snippet:
                start = max(0, m.start() - 40)
                finding.snippet = text[start:m.end() + 80].strip()
    return finding


def wrap_untrusted(label: str, text: str) -> str:
    """Delimit untrusted log text for a prompt. Closing tags inside the text are neutralised."""
    safe = text.replace("</untrusted", "</ untrusted")
    return f'<untrusted_log_data source="{label}">\n{safe}\n</untrusted_log_data>'
