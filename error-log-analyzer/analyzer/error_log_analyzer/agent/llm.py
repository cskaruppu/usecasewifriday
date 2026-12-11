"""LLM access through LiteLLM, so one config line switches between Ollama, vLLM,
Azure OpenAI, OpenAI, Anthropic or any other LiteLLM-supported provider.

Every call is recorded (purpose, model, tokens) for the cost view. When no model is
configured the platform runs in evidence mode and never calls this module.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from error_log_analyzer.config import LLMConfig
from error_log_analyzer.store import Store


@dataclass
class LLMReply:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: list[dict[str, Any]] | None = None
    message: dict[str, Any] | None = None

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, cfg: LLMConfig, store: Store | None = None):
        self.cfg = cfg
        self.store = store
        self._litellm = None
        self.last_error: str | None = None

    @property
    def available(self) -> bool:
        return self.cfg.enabled

    @property
    def label(self) -> str:
        return self.cfg.model if self.available else "none"

    def _lib(self):
        if self._litellm is None:
            import litellm  # heavy import; only when a model is configured

            litellm.drop_params = True  # ignore params a provider does not support
            litellm.suppress_debug_info = True
            self._litellm = litellm
        return self._litellm

    def complete(self, messages: list[dict[str, Any]], *, purpose: str, cluster_id: str | None = None,
                 temperature: float | None = None, max_tokens: int | None = None,
                 tools: list[dict[str, Any]] | None = None, json_mode: bool = False) -> LLMReply:
        if not self.available:
            raise LLMError("No LLM configured")
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.cfg.max_tokens,
            "timeout": self.cfg.timeout_seconds,
        }
        if self.cfg.api_base:
            kwargs["api_base"] = self.cfg.api_base
        if self.cfg.api_key:
            kwargs["api_key"] = self.cfg.api_key
        if self.cfg.api_version:
            kwargs["api_version"] = self.cfg.api_version
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        ok = True
        usage_p = usage_c = 0
        try:
            resp = self._lib().completion(**kwargs)
            choice = resp.choices[0].message
            usage = getattr(resp, "usage", None)
            usage_p = int(getattr(usage, "prompt_tokens", 0) or 0)
            usage_c = int(getattr(usage, "completion_tokens", 0) or 0)
            tool_calls = None
            if getattr(choice, "tool_calls", None):
                tool_calls = [{"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
                              for tc in choice.tool_calls]
            message = {"role": "assistant", "content": choice.content or ""}
            if tool_calls:
                message["tool_calls"] = [{"id": t["id"], "type": "function",
                                          "function": {"name": t["name"], "arguments": t["arguments"]}}
                                         for t in tool_calls]
            self.last_error = None
            return LLMReply(choice.content or "", usage_p, usage_c, tool_calls, message)
        except Exception as exc:  # noqa: BLE001 - provider errors vary widely
            ok = False
            self.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            raise LLMError(self.last_error) from exc
        finally:
            if self.store is not None:
                self.store.execute(
                    "INSERT INTO llm_usage(ts, purpose, model, prompt_tokens, completion_tokens, cluster_id, ok)"
                    " VALUES (?,?,?,?,?,?,?)", (time.time(), purpose, self.cfg.model, usage_p, usage_c, cluster_id,
                                                1 if ok else 0))


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply (tolerates code fences and prose)."""
    m = _FENCE.search(text)
    if m:
        text = m.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("No JSON object in reply")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("Unterminated JSON object in reply")
