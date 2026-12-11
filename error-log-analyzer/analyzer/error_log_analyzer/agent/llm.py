"""LLM access. Claude goes through the official Anthropic SDK (``provider: anthropic``); everything
else (Ollama, vLLM, Azure OpenAI, OpenAI, any LiteLLM-supported provider) goes through LiteLLM.

Every call is recorded (purpose, model, tokens) for the cost view. When no model is
configured the platform runs in evidence mode and never calls this module.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen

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


CLAUDE_DEFAULT = "claude-opus-5-5"

# What the settings page offers. Model lists are suggestions; any id the provider accepts works.
PROVIDERS: list[dict[str, Any]] = [
    {"provider": "none", "title": "No model (evidence mode)", "models": [], "default_model": "", "needs_key": False,
     "key_env": "", "default_api_base": "",
     "help": "Fully offline and deterministic. Guides are built from the evidence and every claim is cited."},
    {"provider": "anthropic", "title": "Claude (Anthropic API)",
     "models": [CLAUDE_DEFAULT, "claude-sonnet-5-5", "claude-haiku-5-5"], "default_model": CLAUDE_DEFAULT,
     "needs_key": True, "key_env": "ANTHROPIC_API_KEY", "default_api_base": "",
     "help": "Needs an API key from the Claude Console (or ANTHROPIC_API_KEY) and pip install anthropic. "
             "claude-opus-5-5 is the most capable; claude-sonnet-5-5 and claude-haiku-5-5 cost less."},
    {"provider": "ollama", "title": "Ollama (local, no key)", "models": ["ollama/llama3.1:8b", "ollama/qwen2.5:7b",
                                                                        "ollama/mistral:7b"],
     "default_model": "ollama/llama3.1:8b", "needs_key": False, "key_env": "",
     "default_api_base": "http://localhost:11434",
     "help": "Runs on this PC. Install Ollama, then: ollama pull llama3.1:8b. Nothing leaves the machine."},
    {"provider": "azure", "title": "Azure OpenAI", "models": ["azure/<deployment-name>"], "default_model": "",
     "needs_key": True, "key_env": "AZURE_API_KEY", "default_api_base": "https://<resource>.openai.azure.com",
     "help": "Model is azure/<your deployment name>; also set api_version."},
    {"provider": "openai", "title": "OpenAI-compatible endpoint", "models": [], "default_model": "",
     "needs_key": True, "key_env": "OPENAI_API_KEY", "default_api_base": "",
     "help": "Any OpenAI-compatible server (vLLM, LM Studio, a gateway): set api_base and model."},
    {"provider": "litellm", "title": "Other (LiteLLM model string)", "models": [], "default_model": "",
     "needs_key": False, "key_env": "", "default_api_base": "",
     "help": "Any provider/model string LiteLLM understands."},
]

_SHORT_PURPOSES = {"classify", "consistency", "ping"}  # tiny answers: least thinking


def list_ollama_models(api_base: str, timeout: float = 5.0) -> list[str]:
    """Models pulled into a local Ollama (GET /api/tags), as LiteLLM model strings."""
    base = (api_base or "http://localhost:11434").rstrip("/")
    with urlopen(Request(base + "/api/tags", headers={"Accept": "application/json"}), timeout=timeout) as r:  # noqa: S310
        data = json.loads(r.read().decode("utf-8"))
    return sorted(f"ollama/{m['name']}" for m in data.get("models", []) if m.get("name"))


class LLMClient:
    def __init__(self, cfg: LLMConfig, store: Store | None = None):
        self.cfg = cfg
        self.store = store
        self._litellm = None
        self._anthropic = None
        self.last_error: str | None = None

    def reconfigure(self, cfg: LLMConfig) -> None:
        """Switch provider, model or key at runtime (settings page)."""
        self.cfg = cfg
        self._anthropic = None
        self.last_error = None

    def ping(self, cfg: LLMConfig | None = None) -> dict[str, Any]:
        """One tiny real call, with ``cfg`` if given (the live client is not changed)."""
        probe = LLMClient(cfg, None) if cfg is not None else LLMClient(self.cfg, None)
        if not probe.available:
            return {"ok": True, "detail": "Evidence mode: no model is called.", "latency_ms": None, "model": "none"}
        t0 = time.perf_counter()
        try:
            reply = probe.complete([{"role": "user", "content": "Reply with the single word: ready"}],
                                   purpose="ping", max_tokens=20)
        except LLMError as exc:
            return {"ok": False, "detail": str(exc), "latency_ms": None, "model": probe.cfg.model}
        return {"ok": True, "detail": f"Model answered: {reply.text.strip()[:60]!r}",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "model": probe.cfg.model}

    @property
    def is_claude(self) -> bool:
        return self.cfg.provider == "anthropic"

    @property
    def available(self) -> bool:
        return self.cfg.enabled

    @property
    def label(self) -> str:
        if not self.available:
            return "none"
        return self.claude_model if self.is_claude else self.cfg.model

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
        if self.is_claude:
            return self._complete_claude(messages, purpose=purpose, cluster_id=cluster_id, max_tokens=max_tokens,
                                         tools=tools)
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages],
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
            self._record(purpose, usage_p, usage_c, cluster_id, ok)

    def _record(self, purpose: str, usage_p: int, usage_c: int, cluster_id: str | None, ok: bool) -> None:
        if self.store is not None and purpose != "ping":
            self.store.execute(
                "INSERT INTO llm_usage(ts, purpose, model, prompt_tokens, completion_tokens, cluster_id, ok)"
                " VALUES (?,?,?,?,?,?,?)", (time.time(), purpose, self.cfg.model, usage_p, usage_c, cluster_id,
                                            1 if ok else 0))

    # -- Claude through the Anthropic SDK -----------------------------------------------

    def _claude(self):
        if self._anthropic is None:
            try:
                import anthropic
            except ImportError as exc:
                raise LLMError("Claude needs the Anthropic SDK: pip install anthropic") from exc
            key = self.cfg.api_key or os.environ.get("ANTHROPIC_API_KEY") or None
            kwargs: dict[str, Any] = {"timeout": float(self.cfg.timeout_seconds), "max_retries": 2}
            if key:
                kwargs["api_key"] = key
            if self.cfg.api_base:
                kwargs["base_url"] = self.cfg.api_base
            self._anthropic = anthropic.Anthropic(**kwargs)
        return self._anthropic

    @property
    def claude_model(self) -> str:
        m = (self.cfg.model or CLAUDE_DEFAULT).strip()
        return m.split("/", 1)[1] if m.startswith("anthropic/") else m

    def _complete_claude(self, messages: list[dict[str, Any]], *, purpose: str, cluster_id: str | None,
                         max_tokens: int | None, tools: list[dict[str, Any]] | None) -> LLMReply:
        import anthropic

        system, conv = to_claude_messages(messages)
        short = purpose in _SHORT_PURPOSES
        # thinking is always on for current Claude models and counts toward max_tokens, so leave room for it;
        # sampling parameters (temperature) are not accepted and are not sent
        params: dict[str, Any] = {
            "model": self.claude_model,
            "max_tokens": max(int(max_tokens or self.cfg.max_tokens), 2048 if short else 16000),
            "messages": conv,
            "output_config": {"effort": "low" if short else (self.cfg.effort or "high")},
        }
        if system:
            params["system"] = system
        if tools:
            params["tools"] = [to_claude_tool(t) for t in tools]
        if self.cfg.fallbacks:
            params["betas"] = ["server-side-fallback-2026-07-01"]
            params["fallbacks"] = "default"
        ok, usage_p, usage_c = True, 0, 0
        try:
            resp = self._claude().beta.messages.create(**params)
            usage_p = int(getattr(resp.usage, "input_tokens", 0) or 0)
            usage_c = int(getattr(resp.usage, "output_tokens", 0) or 0)
            if resp.stop_reason == "refusal":
                details = getattr(resp, "stop_details", None)
                raise LLMError(f"Claude declined this request ({getattr(details, 'category', None) or 'refusal'})")
            text = "".join(b.text for b in resp.content if b.type == "text")
            calls = [{"id": b.id, "name": b.name, "arguments": json.dumps(b.input)}
                     for b in resp.content if b.type == "tool_use"]
            message: dict[str, Any] = {"role": "assistant", "content": text,
                                       "_claude_content": [b.model_dump(mode="json", exclude_none=True)
                                                           for b in resp.content]}
            if calls:
                message["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
            self.last_error = None
            return LLMReply(text, usage_p, usage_c, calls or None, message)
        except LLMError as exc:
            ok = False
            self.last_error = str(exc)
            raise
        except anthropic.AuthenticationError as exc:
            ok = False
            self.last_error = "Claude rejected the API key (check it, or ANTHROPIC_API_KEY)"
            raise LLMError(self.last_error) from exc
        except anthropic.NotFoundError as exc:
            ok = False
            self.last_error = f"Unknown Claude model {self.claude_model!r}"
            raise LLMError(self.last_error) from exc
        except anthropic.RateLimitError as exc:
            ok = False
            self.last_error = "Claude rate limit reached after retries; try again shortly"
            raise LLMError(self.last_error) from exc
        except anthropic.APIStatusError as exc:
            ok = False
            self.last_error = f"Claude API error {exc.status_code}: {str(exc.message)[:300]}"
            raise LLMError(self.last_error) from exc
        except anthropic.APIConnectionError as exc:
            ok = False
            self.last_error = "Cannot reach the Claude API (network or proxy)"
            raise LLMError(self.last_error) from exc
        finally:
            self._record(purpose, usage_p, usage_c, cluster_id, ok)


def to_claude_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-style function tool -> Claude tool definition."""
    fn = tool.get("function", tool)
    return {"name": fn["name"], "description": fn.get("description", ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}}}


def to_claude_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """OpenAI-style chat messages (as the agents build them) -> (system, Claude messages).

    Assistant turns that came from Claude are replayed unchanged (``_claude_content``, thinking blocks
    included); consecutive tool results are merged into one user turn.
    """
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            system_parts.append(str(m.get("content") or ""))
            continue
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                     "content": str(m.get("content") or "")}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) and \
                    all(b.get("type") == "tool_result" for b in out[-1]["content"]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if role == "assistant":
            if m.get("_claude_content"):
                out.append({"role": "assistant", "content": m["_claude_content"]})
                continue
            blocks: list[dict[str, Any]] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": str(m["content"])})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id", ""), "name": fn.get("name", ""), "input": args})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
            continue
        out.append({"role": "user", "content": str(m.get("content") or "")})
    return "\n\n".join(p for p in system_parts if p), out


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
