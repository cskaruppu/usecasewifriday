"""Write the model chain (``llm`` + ``llm_fallbacks``) into the integrations file from the command line.

Used by the Windows setup script and the VS Code tasks. The file gets ``${VAR}`` references only; the keys
stay in the user's environment. Because the integrations file is merged over every config at start-up, the
chain applies to the sample demo, the live demo and ``start`` alike.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from error_log_analyzer.agent.llm import CLAUDE_DEFAULT
from error_log_analyzer.config import LLMConfig, Settings, env_value, expand_env
from error_log_analyzer.ops.integrations import read_file, write_file

PRESETS: dict[str, dict[str, Any]] = {
    "genailab": {"name": "genailab", "provider": "openai_compatible", "api_base": "https://genailab.tcs.in",
                 "model": "azure_ai/Claude Opus 4.6", "api_key": "${ELA_GENAILAB_API_KEY}", "ca_bundle": "system",
                 "timeout_seconds": 60, "cooldown_seconds": 120},
    "claude": {"name": "claude", "provider": "anthropic", "model": CLAUDE_DEFAULT, "api_key": "${ANTHROPIC_API_KEY}",
               "effort": "high", "timeout_seconds": 120, "cooldown_seconds": 120},
    "ollama": {"name": "local-ollama", "provider": "ollama", "model": "ollama/llama3.1:8b",
               "api_base": "http://localhost:11434", "privilege": "minimal", "timeout_seconds": 180,
               "cooldown_seconds": 60},
}
KEY_ENV = {"genailab": "ELA_GENAILAB_API_KEY", "claude": "ANTHROPIC_API_KEY"}


def build_chain(order: list[str], overrides: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    overrides = overrides or {}
    tiers = []
    for name in order:
        if name not in PRESETS:
            raise ValueError(f"Unknown tier {name!r}; choose from {', '.join(PRESETS)}")
        tier = {**PRESETS[name], **{k: v for k, v in overrides.get(name, {}).items() if v is not None}}
        if tier["provider"] == "ollama" and not str(tier["model"]).startswith("ollama/"):
            tier["model"] = "ollama/" + str(tier["model"])
        LLMConfig.model_validate(expand_env(tier))  # fail here, not at start-up
        tiers.append(tier)
    if not tiers:
        raise ValueError("The chain needs at least one tier")
    return tiers


def configure_chain(settings: Settings, order: list[str],
                    overrides: dict[str, dict[str, Any]] | None = None) -> tuple[Path, list[dict[str, Any]]]:
    tiers = build_chain(order, overrides)
    data = read_file(settings)
    data["llm"], data["llm_fallbacks"] = tiers[0], tiers[1:]
    return write_file(settings, data), tiers


def key_status(order: list[str]) -> dict[str, bool]:
    """Which API-key variables are set (never their values)."""
    return {KEY_ENV[n]: bool(env_value(KEY_ENV[n])) for n in order if n in KEY_ENV}
