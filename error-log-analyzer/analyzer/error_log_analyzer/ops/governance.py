"""Admin and governance: who can see what, masking rules, retention, and every model call."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from error_log_analyzer.api.auth import DEFAULT_PERSONA, PERMISSIONS, PERSONAS, Auth
from error_log_analyzer.pipeline.mask import RULES
from error_log_analyzer.store import from_epoch

if TYPE_CHECKING:
    from error_log_analyzer.engine import Engine

_RULE_TEXT = {
    "TOKEN": "JWTs, bearer and basic auth tokens",
    "SECRET": "cloud keys, API keys, and values of password / secret / token fields",
    "EMAIL": "e-mail addresses",
    "CREDIT_CARD": "card numbers (Luhn-checked)",
    "IBAN": "bank account numbers (IBAN)",
    "IP": "IPv4 addresses (when mask_ips is on)",
}


def governance(engine: "Engine", auth: Auth) -> dict[str, Any]:
    users = []
    for name, u in sorted(auth.users().items()):
        role = u.get("role")
        persona = u.get("persona") or ""
        users.append({"username": name, "display_name": u.get("display_name", name), "role": role,
                      "persona": persona if persona in PERSONAS else DEFAULT_PERSONA.get(role, "l1"),
                      "tenants": u.get("tenants") or ["*"]})
    counters = engine.store.counters()
    entities = Counter(r.entity for r in RULES)
    rules = [{"name": e, "description": _RULE_TEXT.get(e, e.lower()), "patterns": n,
              "count": int(counters.get(f"masked:{e}", 0))} for e, n in entities.items()]
    if engine.settings.masking.presidio:
        rules.append({"name": "PERSON / PHONE_NUMBER", "description": "names and phone numbers (Presidio NER)",
                      "patterns": 1, "count": int(sum(v for k, v in counters.items()
                                                      if k in ("masked:PERSON", "masked:PHONE_NUMBER")))})
    oldest = engine.store.scalar("SELECT MIN(ts) FROM events")
    calls = engine.store.query("SELECT ts, purpose, model, prompt_tokens, completion_tokens, cluster_id, ok "
                               "FROM llm_usage ORDER BY ts DESC LIMIT 200")
    for c in calls:
        c["ts"] = from_epoch(c["ts"]).isoformat()
        c["ok"] = bool(c["ok"])
    return {
        "users": users,
        "roles": {perm: sorted(roles) for perm, roles in PERMISSIONS.items()},
        "personas": PERSONAS,
        "masking": {"rules": rules, "presidio": engine.settings.masking.presidio,
                    "mask_ips": engine.settings.masking.mask_ips,
                    "when": "before anything is stored, and so before any model call"},
        "retention": {"hours": engine.settings.engine.retention_hours,
                      "max_events": engine.settings.engine.max_stored_events,
                      "stored_events": engine.store.scalar("SELECT COUNT(*) FROM events", default=0),
                      "oldest": from_epoch(oldest).isoformat() if oldest else None},
        "llm": {"active": engine.llm.label, "calls": len(calls)},
        "llm_calls": calls,
    }
