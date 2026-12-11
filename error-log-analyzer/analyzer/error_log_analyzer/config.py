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


def expand_env(value: Any) -> Any:
    """Recursively replace ${VAR} and ${VAR:-default} in strings."""
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else "")
        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    return value


class LLMConfig(BaseModel):
    provider: str = "none"  # none | ollama | openai | azure | anthropic | litellm (any LiteLLM model string)
    model: str = ""         # LiteLLM model name, e.g. "ollama/llama3.1:8b", "azure/<deployment>", "gpt-4o-mini"
    api_base: str | None = None
    api_key: str | None = None
    api_version: str | None = None
    temperature: float = 0.1
    max_tokens: int = 1500
    timeout_seconds: int = 120
    consistency_samples: int = 3  # extra samples are only drawn for borderline scores

    @property
    def enabled(self) -> bool:
        return self.provider not in ("", "none") and bool(self.model)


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
    presidio: bool = False  # needs: pip install "tcs-error-log-analyzer[presidio]" and a spaCy model


class SecurityConfig(BaseModel):
    jwt_secret: str = "change-me-in-production"
    token_minutes: int = 720
    users_file: str = "config/users.yaml"
    allow_anonymous_viewer: bool = False


class DemoConfig(BaseModel):
    enabled: bool = False
    generator_url: str | None = "http://127.0.0.1:8765"


class Settings(BaseModel):
    name: str = "TCS AI-Driven Application Error Log Analyzer"
    client: str = "Demo client (synthetic)"
    data_dir: str = "data"
    state_dir: str = "state"
    llm: LLMConfig = Field(default_factory=LLMConfig)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    masking: MaskingConfig = Field(default_factory=MaskingConfig)
    demo: DemoConfig = Field(default_factory=DemoConfig)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    knowledge: list[dict[str, Any]] = Field(default_factory=list)  # KB, incidents, CMDB and change providers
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
    return settings
