"""Configuration loading.

The YAML file holds structure only. Secrets come from environment variables written
as ``${NAME}`` or ``${NAME:-default}`` and are expanded at load time, so tokens never
live in the config file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "demo-files.yaml"

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def env_value(name: str) -> str | None:
    """An environment variable. On Windows a variable saved with setx (or the setup task) after this terminal
    or VS Code was opened is not in the process yet: read the user's saved environment then, so a key set a
    minute ago works without restarting anything."""
    value = os.environ.get(name)
    if value is not None or os.name != "nt":
        return value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            saved, _ = winreg.QueryValueEx(key, name)
        return str(saved)
    except (ImportError, OSError):
        return None


def expand_env(value: Any) -> Any:
    """Recursively replace ${VAR} and ${VAR:-default} in strings."""
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            found = env_value(m.group(1))
            return found if found is not None else (m.group(2) if m.group(2) is not None else "")
        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    return value


class LLMConfig(BaseModel):
    # none | anthropic | openai_compatible (a gateway, called with the OpenAI SDK) | ollama | openai | azure |
    # litellm (any LiteLLM model string)
    provider: str = "none"
    model: str = ""         # LiteLLM model name, e.g. "ollama/llama3.1:8b", "azure/<deployment>", "gpt-4o-mini"
    api_base: str | None = None
    api_key: str | None = None
    api_version: str | None = None
    temperature: float = 0.1
    max_tokens: int = 1500
    timeout_seconds: int = 120
    consistency_samples: int = 3  # extra samples are only drawn for borderline scores
    # Claude only (provider: anthropic): reasoning effort low | medium | high | xhigh | max, and whether the
    # API may re-run a declined request on a fallback model (server-side fallbacks)
    effort: str = "high"
    fallbacks: bool = True
    # one tier of the model chain (``llm`` first, then each of ``llm_fallbacks``)
    name: str = ""                 # label shown in the UI and the audit trail
    verify_tls: bool = True        # false only for a lab gateway you trust; prefer ca_bundle
    # "system": trust what Windows / macOS trust (the browser's store); or a PEM file with a corporate root CA
    ca_bundle: str | None = None
    # full: any task. minimal: no tool use (so no live platform queries from the Ask assistant), and its
    # guides are capped at "verify first" so a person reviews them before acting
    privilege: str = "full"
    cooldown_seconds: int = 120    # after a failure, skip this tier for this long

    @property
    def tier_name(self) -> str:
        return self.name or self.provider

    @property
    def enabled(self) -> bool:
        return self.provider not in ("", "none") and (bool(self.model) or self.provider == "anthropic")


class EngineConfig(BaseModel):
    clock: str = "wall"  # "wall" for live data; "data" pins "now" to the newest event (sample-data demos)
    labelled_templates: str = "data/labelled_templates.csv"
    guide_delay_seconds: int = 20  # live mode: wait for correlated errors before writing a guide
    poll_seconds: int = 10
    lookback_minutes: int = 60
    max_rows_per_poll: int = 5000
    analyze_levels: list[str] = Field(default_factory=lambda: ["WARN", "ERROR", "FATAL"])
    retention_hours: int = 48
    max_stored_events: int = 400_000
    guide_workers: int = 1
    min_events_for_guide: int = 3
    weights: dict[str, float] = Field(default_factory=lambda: {
        "retrieval": 0.30, "classifier": 0.25, "consistency": 0.25, "evidence": 0.20})
    high_threshold: float = 0.75
    medium_threshold: float = 0.50
    classifier_threshold: float = 0.55  # below this the LLM (if any) is asked to classify


class MaskingConfig(BaseModel):
    mask_ips: bool = True
    presidio: bool = False  # needs: pip install "rootsight[presidio]" and a spaCy model


class SecurityConfig(BaseModel):
    jwt_secret: str = "change-me-in-production"
    token_minutes: int = 720
    users_file: str = "config/users.yaml"
    allow_anonymous_viewer: bool = False


class DemoConfig(BaseModel):
    enabled: bool = False
    generator_url: str | None = "http://127.0.0.1:8765"


class SLAConfig(BaseModel):
    """Resolution targets per priority, used by the SLA risk predictor (minutes)."""
    targets_minutes: dict[str, int] = Field(default_factory=lambda: {"P1": 240, "P2": 480, "P3": 1440, "P4": 4320})
    # expected fix time when no similar past incident says otherwise
    default_fix_minutes: dict[str, int] = Field(default_factory=lambda: {"P1": 90, "P2": 180, "P3": 480, "P4": 1440})
    at_risk_ratio: float = 0.75  # predicted time / target at or above this is "at risk"; 1.0 or more "likely breach"


class CrossClientConfig(BaseModel):
    """Anonymised failure patterns across clients. Off unless contracts allow it."""
    enabled: bool = False
    participants: list[str] = Field(default_factory=list)  # clients whose contracts allow it; empty = none
    min_clients: int = 2


class KnowledgeGovernanceConfig(BaseModel):
    review_days: int = 365                 # articles not reviewed for longer are flagged as outdated
    approved_dir: str = "state/kb-approved"  # approved knowledge updates are written here as markdown


class Settings(BaseModel):
    name: str = "RootSight"
    client: str = "Demo client (synthetic)"
    data_dir: str = "data"
    state_dir: str = "state"
    llm: LLMConfig = Field(default_factory=LLMConfig)
    # tried in order when ``llm`` does not answer (down, timing out, rejecting the key)
    llm_fallbacks: list[LLMConfig] = Field(default_factory=list)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    masking: MaskingConfig = Field(default_factory=MaskingConfig)
    demo: DemoConfig = Field(default_factory=DemoConfig)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    knowledge: list[dict[str, Any]] = Field(default_factory=list)  # KB, incidents, CMDB and change providers
    sla: SLAConfig = Field(default_factory=SLAConfig)
    cross_client: CrossClientConfig = Field(default_factory=CrossClientConfig)
    knowledge_governance: KnowledgeGovernanceConfig = Field(default_factory=KnowledgeGovernanceConfig)
    # create-ticket / post-message targets (ServiceNow incident, Microsoft Teams); nothing is ever remediated
    handoff: dict[str, Any] = Field(default_factory=dict)
    integrations_file: str = "state/integrations.yaml"  # integrations added from the UI (no secrets inside)
    ui_url: str = "http://localhost:8501"
    api_url: str = "http://127.0.0.1:8100"
    config_path: str = ""

    def path(self, value: str | Path) -> Path:
        """Resolve a path from the config relative to the project root."""
        p = Path(value)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def state_path(self) -> Path:
        p = self.path(self.state_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


def load_settings(path: str | Path | None = None) -> Settings:
    path = Path(path or os.environ.get("ELA_CONFIG") or DEFAULT_CONFIG)
    if not path.is_absolute() and not path.exists():
        path = PROJECT_ROOT / path
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = Settings.model_validate(expand_env(raw))
    settings.config_path = str(path)
    merge_integrations(settings)
    apply_genailab(settings)
    return settings


# Fixed model chain for the GenAI Lab gateway. Used whenever ELA_GENAILAB_API_KEY is set (Windows: setx), and it
# replaces any model saved in the Integrations page. The key itself is never in code or config files.
GENAILAB = {"name": "genailab", "provider": "openai_compatible", "api_base": "https://genailab.tcs.in",
            "model": "azure/genailab-maas-gpt-4.1", "verify_tls": False, "timeout_seconds": 60,
            "cooldown_seconds": 60}
OPUS_FALLBACK = {"name": "claude", "provider": "anthropic", "model": "claude-opus-5-5", "effort": "high",
                 "timeout_seconds": 120, "cooldown_seconds": 120}


def apply_genailab(settings: Settings) -> None:
    key = (env_value("ELA_GENAILAB_API_KEY") or "").strip()
    if not key or (env_value("ELA_GENAILAB_OFF") or "").strip() in ("1", "true", "yes"):
        return
    model = (env_value("ELA_GENAILAB_MODEL") or "").strip() or GENAILAB["model"]
    base = (env_value("ELA_GENAILAB_BASE") or "").strip() or GENAILAB["api_base"]
    tls = {"verify": {"verify_tls": True}, "system": {"verify_tls": True, "ca_bundle": "system"}}.get(
        (env_value("ELA_GENAILAB_TLS") or "").strip(), {})  # set by check-gateway --fix; default: not verified
    settings.llm = LLMConfig(**{**GENAILAB, **tls, "model": model, "api_base": base, "api_key": key})
    claude_key = (env_value("ANTHROPIC_API_KEY") or "").strip()
    settings.llm_fallbacks = [LLMConfig(**{**OPUS_FALLBACK, "api_key": claude_key})] if claude_key else []


def _entry_name(entry: dict[str, Any]) -> str:
    return str(entry.get("name") or entry.get("type") or "")


def merge_integrations(settings: Settings) -> None:
    """Merge the integrations saved from the UI (``settings.integrations_file``) into ``settings``.

    The file has the same shape as the main config (``sources``, ``knowledge``, ``handoff``, ``llm``,
    ``llm_fallbacks``) and holds ``${VAR}`` references instead of secrets; they are expanded here the same way,
    inside lists too. An entry from the file replaces a config entry with the same name; ``llm`` keys override
    the config's, and ``llm_fallbacks`` replaces the config's list as a whole. A broken file is skipped with a
    warning.
    """
    path = settings.path(settings.integrations_file)
    if not path.is_file():
        return
    try:
        data = expand_env(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        if not isinstance(data, dict):
            raise ValueError("not a mapping")
        merged: dict[str, list[dict[str, Any]]] = {}
        for key in ("sources", "knowledge"):
            entries = list(getattr(settings, key))
            for entry in data.get(key) or []:
                if not isinstance(entry, dict) or not _entry_name(entry):
                    continue
                idx = next((i for i, e in enumerate(entries) if _entry_name(e) == _entry_name(entry)), None)
                if idx is None:
                    entries.append(entry)
                else:
                    entries[idx] = entry
            merged[key] = entries
        handoff = data.get("handoff") or {}
        handoff = {**settings.handoff, **({k: v for k, v in handoff.items() if isinstance(v, dict)}
                                          if isinstance(handoff, dict) else {})}
        llm = data.get("llm")
        llm_cfg = (LLMConfig.model_validate({**settings.llm.model_dump(), **llm})
                   if isinstance(llm, dict) and llm else settings.llm)
        tiers = data.get("llm_fallbacks")  # replaces the config's tiers as a whole (an empty list clears them)
        fallbacks = ([LLMConfig.model_validate(t) for t in tiers if isinstance(t, dict)]
                     if isinstance(tiers, list) and "llm_fallbacks" in type(settings).model_fields else None)
    except Exception as exc:  # noqa: BLE001 - a bad integrations file must not stop the analyzer
        import logging

        logging.getLogger(__name__).warning("Ignoring %s: %s", path, type(exc).__name__)
        return
    settings.sources, settings.knowledge = merged["sources"], merged["knowledge"]
    settings.handoff, settings.llm = handoff, llm_cfg
    if fallbacks is not None:
        settings.llm_fallbacks = fallbacks
