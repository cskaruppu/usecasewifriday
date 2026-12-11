"""Automated check of the GenAI Lab LiteLLM gateway, step by step, with an optional fix.

Steps: API key present -> TLS mode that works (verified, Windows certificate store, or off) -> where the
OpenAI-style API lives (/, /v1, /litellm, /litellm/v1) -> which chat models this key may use -> whether the
chosen model is one of them (else the best allowed one) -> one real test question. With ``fix`` the working
address, model and TLS mode are saved as user environment variables (read by ``config.apply_genailab``) and the
running engine switches to them at once. The key is never printed, logged or returned.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any

from error_log_analyzer.config import GENAILAB, OPUS_FALLBACK, LLMConfig, env_value

NOT_CHAT = ("embedding", "whisper", "tts", "dall-e", "image", "rerank", "moderation")
# Most capable first; the first allowed one is used when the chosen model is not allowed.
PREFERENCE = ("opus", "claude", "gpt-5", "gpt-4.1", "gpt-4o", "mini", "nano")
TLS_MODES = (("verify", {"verify_tls": True, "ca_bundle": None}, "certificate verified"),
             ("system", {"verify_tls": True, "ca_bundle": "system"}, "Windows certificate store"),
             ("off", {"verify_tls": False, "ca_bundle": None}, "NOT verified (lab gateway)"))


def chat_models(models: list[str] | None) -> list[str]:
    return [m for m in models or [] if not any(w in m.lower() for w in NOT_CHAT)]


def best_model(allowed: list[str]) -> str | None:
    for word in PREFERENCE:
        hits = [m for m in allowed if word in m.lower() and not (word not in ("mini", "nano") and
                                                                 ("mini" in m.lower() or "nano" in m.lower()))]
        if hits:
            return sorted(hits)[0]
    return allowed[0] if allowed else None


def _step(steps: list[dict[str, Any]], ok: bool | None, title: str, detail: str = "") -> bool:
    steps.append({"ok": ok, "step": len(steps) + 1, "title": title, "detail": detail})
    return bool(ok)


def gateway_check(model: str | None = None, api_base: str | None = None, fix: bool = False,
                  engine: Any = None, timeout: float = 15.0) -> dict[str, Any]:
    from error_log_analyzer.agent.llm import _ping_one, discover_gateway

    steps: list[dict[str, Any]] = []
    key = (env_value("ELA_GENAILAB_API_KEY") or "").strip()
    base = (api_base or env_value("ELA_GENAILAB_BASE") or GENAILAB["api_base"]).strip().rstrip("/")
    wanted = (model or env_value("ELA_GENAILAB_MODEL") or GENAILAB["model"]).strip()
    out: dict[str, Any] = {"ok": False, "steps": steps, "api_base": None, "model": None, "tls": None,
                           "models": [], "saved": False}
    if not _step(steps, bool(key), "API key", "ELA_GENAILAB_API_KEY is set" if key else
                 "ELA_GENAILAB_API_KEY is not set: run  setx ELA_GENAILAB_API_KEY \"<key>\"  then try again"):
        return out

    found, res = None, {}
    for mode, tls, label in TLS_MODES:
        cfg = LLMConfig(**{**GENAILAB, **tls, "api_base": base, "model": wanted, "api_key": key})
        res = discover_gateway(cfg, timeout=timeout)
        if res.get("api_base"):
            found = (mode, tls, label, res)
            break
        if not any(t.get("error") == "certificate not trusted" for t in res.get("tried", [])):
            break  # not a certificate problem: another TLS mode will not help
    if not found:
        tried = "; ".join(f"{t['url']} -> {t.get('status') or t.get('error')}" for t in (res.get("tried") or []))
        _step(steps, False, "Reach the gateway", res.get("error") or f"No OpenAI-style API found. Tried: {tried or base}"
              " (VPN or office network needed?)")
        return out
    mode, tls, label, res = found
    _step(steps, True, "Secure connection", label + (" - consider ca_bundle: system" if mode == "off" else ""))
    _step(steps, True, "API address", res["api_base"])
    out.update(api_base=res["api_base"], tls=mode)
    if res.get("error"):  # 401/403 on /models: the address is right, the key is not accepted
        _step(steps, False, "Key accepted", res["error"])
        return out

    allowed = chat_models(res.get("models"))
    out["models"] = allowed
    _step(steps, bool(allowed), "Models this key can use",
          ", ".join(allowed) if allowed else "The gateway lists no chat model for this key")
    if not allowed:
        return out
    chosen = wanted if wanted in allowed else best_model(allowed)
    _step(steps, True, "Chosen model",
          wanted if wanted in allowed else f"{wanted!r} is not allowed for this key; using {chosen}")
    out["model"] = chosen

    cfg = LLMConfig(**{**GENAILAB, **tls, "api_base": res["api_base"], "model": chosen, "api_key": key})
    t0 = time.perf_counter()
    ping = _ping_one(cfg)
    ms = round((time.perf_counter() - t0) * 1000)
    if not _step(steps, bool(ping.get("ok")), "Test question",
                 (f"{chosen} answered in {ms} ms: {ping.get('detail')}" if ping.get("ok") else str(ping.get("detail")))):
        return out
    out["ok"] = True

    if fix:
        saved = _save_env({"ELA_GENAILAB_BASE": res["api_base"], "ELA_GENAILAB_MODEL": chosen, "ELA_GENAILAB_TLS": mode})
        out["saved"] = saved
        if engine is not None:
            from error_log_analyzer.ops.llm_settings import _reconfigure

            claude_key = (env_value("ANTHROPIC_API_KEY") or "").strip()
            fallbacks = [LLMConfig(**{**OPUS_FALLBACK, "api_key": claude_key})] if claude_key else []
            _reconfigure(engine, cfg, fallbacks)
            engine.settings.llm, engine.settings.llm_fallbacks = cfg, fallbacks
        _step(steps, True, "Saved and applied",
              ("Saved for your Windows user; " if saved else "Applied to this process only; ")
              + ("the running app now uses it." if engine is not None else "restart the demo to use it."))
    return out


def _save_env(values: dict[str, str]) -> bool:
    """User environment variables: os.environ now, and HKCU\\Environment on Windows (what setx writes)."""
    os.environ.update(values)
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            for name, value in values.items():
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        return True
    except OSError:
        return False


def print_report(res: dict[str, Any]) -> None:
    for s in res["steps"]:
        mark = "ok" if s["ok"] else "!!" if s["ok"] is False else "--"
        print(f"[{mark}] {s['step']}. {s['title']}: {s['detail']}")
    print("RESULT: the gateway works" if res["ok"] else "RESULT: not working yet (see the first [!!] line)")
