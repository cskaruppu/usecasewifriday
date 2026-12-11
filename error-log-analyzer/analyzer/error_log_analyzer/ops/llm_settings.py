"""AI model settings (admin): show, test and change the LLM and its fallback chain at runtime.

The primary model is ``settings.llm``; ``settings.llm_fallbacks`` are tried in order when it does not answer.
Both are persisted in the integrations file (``settings.integrations_file``) under ``llm:`` and
``llm_fallbacks:``, which ``config.load_settings`` merges at start-up (``llm_fallbacks`` is replaced as a
whole). API keys follow the same rule as every other secret: a key typed into the form goes into this
process's environment for this run only (``ELA_LLM_API_KEY`` for the primary, ``ELA_LLM_FALLBACK_<N>_API_KEY``
for fallback tier N, counting from 1) and the file stores the ``${...}`` reference; a reference such as
``${ANTHROPIC_API_KEY}`` is stored as it is. Keys are never returned or logged. ``provider: none`` is
evidence mode (no model at all).
"""

from __future__ import annotations

import inspect
import os
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from error_log_analyzer.agent.llm import PROVIDERS, list_ollama_models
from error_log_analyzer.config import LLMConfig, Settings, expand_env
from error_log_analyzer.connectors._common import MASK, scrub
from error_log_analyzer.connectors._http import register_secrets
from error_log_analyzer.ops.integrations import (
    _ENV_SET, _LOCK, _REF_RE, IntegrationError, is_reference, powershell_hint, read_file, read_main_config,
    store_secret, write_file,
)

LLM_KEY_ENV = "ELA_LLM_API_KEY"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PRIVILEGES = ("full", "minimal")
DEFAULT_OLLAMA = "http://localhost:11434"
_VIEW_ONLY = {"tier", "index", "api_key_set"}  # keys the GET view adds; ignored when sent back


def fallback_env(n: int) -> str:
    return f"ELA_LLM_FALLBACK_{n}_API_KEY"


def _provider(pid: str) -> dict[str, Any]:
    return next((p for p in PROVIDERS if p["provider"] == pid), {})


def supports_fallbacks(settings: Settings) -> bool:
    return "llm_fallbacks" in type(settings).model_fields


def _tiers(settings: Settings) -> list[LLMConfig]:
    return list(getattr(settings, "llm_fallbacks", None) or [])


def _raw(settings: Settings) -> tuple[Any, list[dict[str, Any]]]:
    """(primary api_key as written, fallback tiers as written) from the integrations file, else the config."""
    file_data = read_file(settings)
    main = read_main_config(settings)
    file_llm = file_data.get("llm") or {}
    primary = file_llm.get("api_key") if "api_key" in file_llm else (main.get("llm") or {}).get("api_key")
    tiers = file_data["llm_fallbacks"] if "llm_fallbacks" in file_data else (main.get("llm_fallbacks") or [])
    return primary, [t if isinstance(t, dict) else {} for t in (tiers if isinstance(tiers, list) else [])]


def _key_view(raw: Any, value: Any) -> str:
    if is_reference(raw):
        return str(raw).strip()
    return MASK if value else ""


def _key_set(cfg: LLMConfig) -> bool:
    key_env = _provider(cfg.provider).get("key_env") or ""
    return bool(cfg.api_key) or bool(key_env and os.environ.get(key_env))


def _known_keys(settings: Settings) -> set[str]:
    keys = [settings.llm.api_key] + [t.api_key for t in _tiers(settings)]
    return {str(k) for k in keys if k and len(str(k)) >= 4}


def view(engine: Any) -> dict[str, Any]:
    settings: Settings = engine.settings
    raw_primary, raw_tiers = _raw(settings)
    secrets = _known_keys(settings)
    current = settings.llm.model_dump()
    current["api_key"] = _key_view(raw_primary, settings.llm.api_key)
    current["api_key_set"] = _key_set(settings.llm)
    fallbacks = []
    for i, tier in enumerate(_tiers(settings)):
        item = tier.model_dump()
        raw_key = raw_tiers[i].get("api_key") if i < len(raw_tiers) else None
        item["api_key"] = _key_view(raw_key, tier.api_key)
        item["api_key_set"] = _key_set(tier)
        item["tier"] = i + 1
        fallbacks.append(item)
    chain: list[dict[str, Any]] = []
    status = getattr(engine.llm, "status", None)
    if callable(status):
        for entry in status() or []:
            entry = dict(entry)
            if entry.get("last_error"):
                entry["last_error"] = scrub(entry["last_error"], secrets)
            entry.pop("api_key", None)
            chain.append(entry)
    last_error = getattr(engine.llm, "last_error", None)
    file_data = read_file(settings)
    return {"current": current, "fallbacks": fallbacks, "chain": chain, "providers": PROVIDERS,
            "active": engine.llm.label, "last_error": scrub(last_error, secrets) if last_error else None,
            "origin": "ui" if file_data.get("llm") or "llm_fallbacks" in file_data else "config",
            "supports_fallbacks": supports_fallbacks(settings)}


def _merge(base: LLMConfig, raw_key: Any, config: dict[str, Any], what: str = "AI model") -> dict[str, Any]:
    """``base`` with ``config`` applied; the key stays a ``${VAR}`` reference where one is known."""
    config = {k: v for k, v in (config or {}).items() if k not in _VIEW_ONLY}
    unknown = sorted(set(config) - set(LLMConfig.model_fields))
    if unknown:
        raise IntegrationError(400, f"Unknown {what} setting(s): {', '.join(unknown)}")
    merged = base.model_dump()
    merged["api_key"] = str(raw_key).strip() if is_reference(raw_key) else (base.api_key or None)
    new_provider = config.get("provider") and config.get("provider") != base.provider
    if new_provider:  # never send one provider's stored key to another provider
        env = _provider(str(config["provider"])).get("key_env")
        merged["api_key"] = f"${{{env}}}" if env else None
    for key, value in config.items():
        if isinstance(value, str):
            value = value.strip()
        if key == "api_key":
            if value in (None, ""):
                merged["api_key"] = None
            elif not (isinstance(value, str) and set(value) == {"*"}):  # the mask means "keep the stored key"
                merged["api_key"] = str(value)
            continue
        merged[key] = None if value == "" and key in ("api_base", "api_version", "ca_bundle") else value
    if merged.get("provider") not in {p["provider"] for p in PROVIDERS}:
        raise IntegrationError(400, f"{what}: provider must be one of "
                                    + ", ".join(p["provider"] for p in PROVIDERS))
    if merged.get("effort") not in EFFORTS:
        raise IntegrationError(400, f"{what}: effort must be one of {', '.join(EFFORTS)}")
    if merged.get("privilege", "full") not in PRIVILEGES:
        raise IntegrationError(400, f"{what}: privilege must be one of {', '.join(PRIVILEGES)}")
    key = merged.get("api_key")
    if isinstance(key, str) and "${" in key and not is_reference(key):
        raise IntegrationError(400, f"{what}: api_key must be a plain ${{VAR}} reference (no default value) or "
                                    "the key itself")
    return merged


def _validate(merged: dict[str, Any], what: str = "AI model") -> LLMConfig:
    try:
        return LLMConfig.model_validate(expand_env(merged))
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise IntegrationError(400, f"Invalid {what} setting(s): {fields}") from None


def _reconfigure(engine: Any, cfg: LLMConfig, fallbacks: list[LLMConfig] | None) -> None:
    fn = engine.llm.reconfigure
    if fallbacks is not None and "fallbacks" in inspect.signature(fn).parameters:
        fn(cfg, fallbacks=fallbacks)
    else:
        fn(cfg)


def _tier_base(settings: Settings, raw_tiers: list[dict[str, Any]], tier: dict[str, Any],
               position: int) -> tuple[LLMConfig, Any]:
    """The existing tier an incoming one updates: same ``name`` if given, else the same position."""
    current = _tiers(settings)
    idx = None
    if tier.get("name"):
        idx = next((i for i, t in enumerate(current) if getattr(t, "name", None) == tier["name"]), None)
    if idx is None and position < len(current):
        idx = position
    if idx is None:
        return LLMConfig(), None
    return current[idx], raw_tiers[idx].get("api_key") if idx < len(raw_tiers) else None


def test(engine: Any, config: dict[str, Any], tier: int | None = None) -> dict[str, Any]:
    """One tiny real call with the given settings (``tier`` N: fallback N, from 1). Saves nothing."""
    settings: Settings = engine.settings
    raw_primary, raw_tiers = _raw(settings)
    if tier:
        tiers = _tiers(settings)
        if not 1 <= tier <= len(tiers):
            raise IntegrationError(400, f"There is no fallback tier {tier} (there are {len(tiers)})")
        base, raw_key, what = tiers[tier - 1], (raw_tiers[tier - 1].get("api_key")
                                                 if tier - 1 < len(raw_tiers) else None), f"fallback {tier}"
    else:
        base, raw_key, what = settings.llm, raw_primary, "AI model"
    cfg = _validate(_merge(base, raw_key, config, what), what)
    secrets = _known_keys(settings) | ({cfg.api_key} if cfg.api_key and len(cfg.api_key) >= 4 else set())
    register_secrets(secrets)
    result = dict(engine.llm.ping(cfg))
    result["detail"] = scrub(result.get("detail") or "", secrets)
    if tier:
        result["tier"] = tier
    return result


def _store_key(merged: dict[str, Any], var: str, field: str, persist: list[dict[str, str]],
               warnings: list[str], new_vars: list[str]) -> None:
    key = merged.get("api_key")
    if key and not is_reference(key):
        merged["api_key"] = store_secret(var, str(key))
        new_vars.append(var)
        persist.append({"env": var, "field": field, "powershell": powershell_hint(var)})
    elif key:
        ref = _REF_RE.match(str(key).strip()).group(1)  # type: ignore[union-attr]
        if not os.environ.get(ref):
            warnings.append(f"{ref} ({field}) is not set in the analyzer's environment. Set it (setx {ref} ...) "
                            "and restart, or enter the key instead.")


def _key_warning(cfg: LLMConfig, what: str) -> str | None:
    prov = _provider(cfg.provider)
    if prov.get("needs_key") and not _key_set(cfg):
        return f"{what}: no API key. Enter one here or set {prov.get('key_env') or 'the key'} in the environment."
    return None


def save(engine: Any, config: dict[str, Any], fallbacks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Apply the primary settings (and, if given, the fallback tiers) at once and persist them without keys."""
    settings: Settings = engine.settings
    if fallbacks is not None and not supports_fallbacks(settings):
        raise IntegrationError(400, "This version of the analyzer has no fallback chain")
    with _LOCK:
        file_data = read_file(settings)
        raw_primary, raw_tiers = _raw(settings)
        primary = _merge(settings.llm, raw_primary, config)
        _validate(primary)
        tiers: list[dict[str, Any]] = []
        for i, tier in enumerate(fallbacks or []):
            if not isinstance(tier, dict):
                raise IntegrationError(400, f"fallback {i + 1} must be an object")
            base, raw_key = _tier_base(settings, raw_tiers, tier, i)
            merged = _merge(base, raw_key, tier, f"fallback {i + 1}")
            _validate(merged, f"fallback {i + 1}")
            tiers.append(merged)
        persist: list[dict[str, str]] = []
        warnings: list[str] = []
        new_vars: list[str] = []
        used = {_REF_RE.match(str(m["api_key"]).strip()).group(1)  # type: ignore[union-attr]
                for m in [primary, *tiers] if is_reference(m.get("api_key"))}
        try:
            _store_key(primary, LLM_KEY_ENV, "api_key", persist, warnings, new_vars)
            for n, merged in enumerate(tiers, 1):
                var = fallback_env(n)
                while var in used and merged.get("api_key") and not is_reference(merged["api_key"]):
                    var += "_B"  # a kept reference already uses this name (tiers were reordered)
                used.add(var)
                _store_key(merged, var, f"fallbacks[{n}].api_key", persist, warnings, new_vars)
            primary_cfg = _validate(primary)
            tier_cfgs = [_validate(m, f"fallback {n}") for n, m in enumerate(tiers, 1)]
            if config or "llm" in file_data:
                file_data["llm"] = primary
            if fallbacks is not None:
                file_data["llm_fallbacks"] = tiers
            path = write_file(settings, file_data)
        except Exception:
            for var in new_vars:  # nothing was saved: forget the keys put in the environment
                os.environ.pop(var, None)
                _ENV_SET.discard(var)
            raise
        for msg in [_key_warning(primary_cfg, "AI model")] + [_key_warning(c, f"fallback {n}")
                                                             for n, c in enumerate(tier_cfgs, 1)]:
            if msg:
                warnings.append(msg)
        settings.llm = primary_cfg
        if fallbacks is not None:
            settings.llm_fallbacks = tier_cfgs
        _reconfigure(engine, primary_cfg, tier_cfgs if fallbacks is not None else None)
    v = view(engine)
    out: dict[str, Any] = {"ok": True, "current": v["current"], "fallbacks": v["fallbacks"], "chain": v["chain"],
                           "active": v["active"], "saved_to": str(path), "secrets_to_persist": persist,
                           "warnings": warnings}
    if persist:
        out["note"] = ("Keys are not in the file. They are set for this run only; run the commands in "
                       "secrets_to_persist in PowerShell, with your key, so they are there after a restart.")
    return out


def ollama_models(engine: Any, api_base: str | None = None) -> dict[str, Any]:
    """Models pulled into an Ollama server; an unreachable server is an error message, not an exception."""
    cfg = engine.settings.llm
    base = (api_base or (cfg.api_base if cfg.provider == "ollama" else None) or DEFAULT_OLLAMA).strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return {"models": [], "api_base": base, "error": "api_base must be an http(s) URL such as "
                                                         f"{DEFAULT_OLLAMA}"}
    try:
        models = list_ollama_models(base)
    except Exception as exc:  # noqa: BLE001 - urllib errors, timeouts, bad JSON
        reason = getattr(exc, "reason", None) or exc
        return {"models": [], "api_base": base,
                "error": f"Ollama is not reachable at {base} ({type(exc).__name__}: {str(reason)[:160]}). "
                         "Is it installed and running (ollama serve)?"}
    out: dict[str, Any] = {"models": models, "api_base": base}
    if not models:
        out["error"] = "Ollama answered but has no models yet: run  ollama pull llama3.1:8b"
    return out
