"""LLM access as a chain of tiers: ``llm`` first, then each of ``llm_fallbacks`` when it does not answer.

Claude goes through the official Anthropic SDK (``provider: anthropic``); an OpenAI-compatible gateway
(``provider: openai_compatible``) through the OpenAI SDK; everything else (Ollama, Azure OpenAI, OpenAI,
any LiteLLM-supported provider) through LiteLLM.

Every call is recorded (purpose, model, tokens) for the cost view. When no model is
configured the platform runs in evidence mode and never calls this module.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

from error_log_analyzer.config import LLMConfig, env_value
from error_log_analyzer.store import Store


@dataclass
class LLMReply:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: list[dict[str, Any]] | None = None
    message: dict[str, Any] | None = None
    model: str = ""               # the model that answered
    tier: str = ""                # its name in the chain
    privilege: str = "full"
    fell_back_from: list[str] = field(default_factory=list)  # tiers that failed first

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMError(RuntimeError):
    pass


class LLMRefused(LLMError):
    """The model declined the request. Not retried on another tier."""


log = logging.getLogger(__name__)

# what a tier with ``privilege: minimal`` may do: advisory text only, never tool use
MINIMAL_PURPOSES = {"rca", "consistency", "classify", "ping", "check"}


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
    {"provider": "openai_compatible", "title": "OpenAI-compatible gateway (e.g. GenAI Lab)",
     "models": ["azure_ai/Claude Opus 4.6", "azure/genailab-maas-gpt-4.1", "azure/genailab-maas-gpt-5-mini",
                "azure/genailab-maas-gpt-4.1-mini", "azure/genailab-maas-gpt-4o-mini", "azure/genailab-maas-gpt-4.1-nano"],
     "default_model": "azure_ai/Claude Opus 4.6", "needs_key": True,
     "key_env": "ELA_GENAILAB_API_KEY", "default_api_base": "https://genailab.tcs.in",
     "help": "A gateway that speaks the OpenAI chat API, such as the GenAI Lab LiteLLM gateway (the /litellm "
             "path is found automatically). Use a model your key is allowed to use: Test lists them if not. For a "
             "corporate certificate, set CA bundle to system (the Windows certificate store)."},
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
     "help": "Any provider/model string LiteLLM understands. For the GenAI Lab gateway use 'OpenAI-compatible "
             "gateway' instead."},
]

_SHORT_PURPOSES = {"classify", "consistency", "ping"}  # tiny answers: least thinking


def list_ollama_models(api_base: str, timeout: float = 5.0) -> list[str]:
    """Models pulled into a local Ollama (GET /api/tags), as LiteLLM model strings."""
    base = (api_base or "http://localhost:11434").rstrip("/")
    with urlopen(Request(base + "/api/tags", headers={"Accept": "application/json"}), timeout=timeout) as r:  # noqa: S310
        data = json.loads(r.read().decode("utf-8"))
    return sorted(f"ollama/{m['name']}" for m in data.get("models", []) if m.get("name"))


class _Tier:
    """One model endpoint: Claude (Anthropic SDK), an OpenAI-compatible gateway (OpenAI SDK), or LiteLLM."""

    def __init__(self, cfg: LLMConfig, store: Store | None = None, index: int = 0):
        if cfg.provider in ("litellm", "openai") and cfg.api_base and "11434" not in cfg.api_base:
            # a generic provider pointed at a gateway address: send the model name to that gateway as written
            # (LiteLLM would read "azure/..." as Azure OpenAI and never reach the gateway)
            cfg = cfg.model_copy(update={"provider": "openai_compatible"})
        self.cfg = cfg
        self.store = store
        self.index = index
        self._litellm = None
        self._anthropic = None
        self._openai = None
        self._send_temperature = True
        self._base: str | None = None        # the gateway's API path, once discovered
        self._discovered = False
        self._models: list[str] | None = None
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self.calls = 0
        self.failures = 0

    @property
    def name(self) -> str:
        return self.cfg.tier_name

    @property
    def privilege(self) -> str:
        return "minimal" if self.cfg.privilege == "minimal" else "full"

    @property
    def is_claude(self) -> bool:
        return self.cfg.provider == "anthropic"

    @property
    def label(self) -> str:
        return self.claude_model if self.is_claude else self.cfg.model

    def allows(self, purpose: str, tools: list[dict[str, Any]] | None) -> bool:
        if self.privilege == "full":
            return True
        return not tools and (purpose in MINIMAL_PURPOSES or purpose.startswith("report:"))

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
        self.calls += 1
        try:
            if self.is_claude:
                reply = self._complete_claude(messages, purpose=purpose, cluster_id=cluster_id,
                                              max_tokens=max_tokens, tools=tools)
            elif self.cfg.provider == "openai_compatible":
                reply = self._complete_openai(messages, purpose=purpose, cluster_id=cluster_id,
                                              temperature=temperature, max_tokens=max_tokens, tools=tools)
            else:
                reply = self._complete_litellm(messages, purpose=purpose, cluster_id=cluster_id,
                                               temperature=temperature, max_tokens=max_tokens, tools=tools,
                                               json_mode=json_mode)
        except LLMError:
            self.failures += 1
            raise
        self.last_ok = time.time()
        reply.model, reply.tier, reply.privilege = self.label, self.name, self.privilege
        return reply

    # -- LiteLLM (Ollama, Azure OpenAI, OpenAI, others) ---------------------------------

    def _complete_litellm(self, messages: list[dict[str, Any]], *, purpose: str, cluster_id: str | None,
                          temperature: float | None, max_tokens: int | None,
                          tools: list[dict[str, Any]] | None, json_mode: bool) -> LLMReply:
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": _plain(messages),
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
            reply = _from_openai_response(resp)
            usage_p, usage_c = reply.prompt_tokens, reply.completion_tokens
            self.last_error = None
            return reply
        except Exception as exc:  # noqa: BLE001 - provider errors vary widely
            ok = False
            self.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            raise LLMError(self.last_error) from exc
        finally:
            self._record(purpose, usage_p, usage_c, cluster_id, ok)

    # -- OpenAI-compatible gateway through the OpenAI SDK --------------------------------

    def _gateway(self):
        if self._openai is None:
            try:
                import httpx
                import openai
            except ImportError as exc:
                raise LLMError("The gateway needs the OpenAI SDK: pip install openai") from exc
            if not self.cfg.api_base:
                raise LLMError(f"{self.name}: api_base is required for an OpenAI-compatible gateway")
            http = httpx.Client(verify=tls_verify(self.cfg), timeout=float(self.cfg.timeout_seconds))
            self._openai = openai.OpenAI(base_url=(self._base or self.cfg.api_base).rstrip("/"),
                                         api_key=gateway_key(self.cfg), http_client=http, max_retries=1,
                                         timeout=float(self.cfg.timeout_seconds))
        return self._openai

    def _rediscover(self, exc: Exception) -> bool:
        """After a 404: find the gateway's real API path once (LiteLLM proxies often live under /litellm).
        True when a different path was found and the call should be retried."""
        if self._discovered:
            return False
        self._discovered = True
        found = discover_gateway(self.cfg)
        self._models = found.get("models")
        base = found.get("api_base")
        if base and base.rstrip("/") != (self._base or self.cfg.api_base or "").rstrip("/"):
            log.info("Gateway %s: API found at %s (configured %s)", self.name, base, self.cfg.api_base)
            self._base, self._openai = base, None
            return True
        return False

    def _complete_openai(self, messages: list[dict[str, Any]], *, purpose: str, cluster_id: str | None,
                         temperature: float | None, max_tokens: int | None,
                         tools: list[dict[str, Any]] | None) -> LLMReply:
        kwargs: dict[str, Any] = {"model": self.cfg.model, "messages": _plain(messages),
                                  "max_tokens": max_tokens or self.cfg.max_tokens}
        if self._send_temperature:
            kwargs["temperature"] = self.cfg.temperature if temperature is None else temperature
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        ok, usage_p, usage_c = True, 0, 0
        try:
            import openai

            client = self._gateway()
            try:
                resp = client.chat.completions.create(**kwargs)
            except openai.NotFoundError as exc:
                if not self._rediscover(exc):
                    raise
                resp = self._gateway().chat.completions.create(**kwargs)
            except openai.BadRequestError as exc:
                # models that think before answering reject sampling parameters: retry once without
                if "temperature" in kwargs and re.search(r"temperature|top_p|sampling", str(exc), re.I):
                    self._send_temperature = False
                    kwargs.pop("temperature")
                    resp = client.chat.completions.create(**kwargs)
                else:
                    raise
            reply = _from_openai_response(resp)
            usage_p, usage_c = reply.prompt_tokens, reply.completion_tokens
            self.last_error = None
            return reply
        except LLMError as exc:
            ok = False
            self.last_error = str(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - map SDK errors to one message the UI can show
            ok = False
            self.last_error = _gateway_error(self.name, exc) + self._model_hint(exc)
            raise LLMError(self.last_error) from exc
        finally:
            self._record(purpose, usage_p, usage_c, cluster_id, ok)

    def _model_hint(self, exc: Exception) -> str:
        """When the gateway does not know the model name, list the names it does know."""
        if not re.search(r"model", str(exc), re.I) or not getattr(exc, "status_code", None) in (400, 404):
            return ""
        if self._models is None:
            self._models = discover_gateway(self.cfg).get("models")
        if not self._models or self.cfg.model in self._models:
            return ""
        close = difflib.get_close_matches(self.cfg.model, self._models, n=3, cutoff=0.3)
        return (f". The gateway has no model named {self.cfg.model!r}; "
                + (f"closest: {', '.join(close)}" if close else f"it offers: {', '.join(self._models[:8])}"))

    def _record(self, purpose: str, usage_p: int, usage_c: int, cluster_id: str | None, ok: bool) -> None:
        if self.store is not None and purpose != "ping":
            model = self.cfg.model or self.label
            if self.index:
                model = f"{model} (fallback {self.index}: {self.name})"
            self.store.execute(
                "INSERT INTO llm_usage(ts, purpose, model, prompt_tokens, completion_tokens, cluster_id, ok)"
                " VALUES (?,?,?,?,?,?,?)", (time.time(), purpose, model, usage_p, usage_c, cluster_id,
                                            1 if ok else 0))

    # -- Claude through the Anthropic SDK -----------------------------------------------

    def _claude(self):
        if self._anthropic is None:
            try:
                import anthropic
            except ImportError as exc:
                raise LLMError("Claude needs the Anthropic SDK: pip install anthropic") from exc
            key = self.cfg.api_key or env_value("ANTHROPIC_API_KEY") or None
            kwargs: dict[str, Any] = {"timeout": float(self.cfg.timeout_seconds), "max_retries": 2}
            if key:
                kwargs["api_key"] = key
            if self.cfg.api_base:
                kwargs["base_url"] = self.cfg.api_base
            try:
                self._anthropic = anthropic.Anthropic(**kwargs)
            except Exception as exc:  # noqa: BLE001 - e.g. no key anywhere: a tier failure, not a crash
                raise LLMError(f"{self.name}: no Claude API key (set ANTHROPIC_API_KEY or api_key)") from exc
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
                raise LLMRefused(f"Claude declined this request ({getattr(details, 'category', None) or 'refusal'})")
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
            self.last_error = (access_hint(str(exc.message), self.cfg, self.claude_model)
                               or f"Claude API error {exc.status_code}: {str(exc.message)[:300]}")
            raise LLMError(self.last_error) from exc
        except anthropic.APIConnectionError as exc:
            ok = False
            self.last_error = "Cannot reach the Claude API (network or proxy)"
            raise LLMError(self.last_error) from exc
        except Exception as exc:  # noqa: BLE001 - e.g. no credential anywhere: a tier failure, not a crash
            ok = False
            msg = str(exc)
            self.last_error = (f"{self.name}: no Claude API key (set ANTHROPIC_API_KEY or api_key)"
                               if "authentication" in msg.lower() else f"{self.name}: {type(exc).__name__}: {msg[:300]}")
            raise LLMError(self.last_error) from exc
        finally:
            self._record(purpose, usage_p, usage_c, cluster_id, ok)



class LLMClient:
    """The model chain: ``llm`` first, then each of ``llm_fallbacks`` in order.

    A tier that fails (unreachable, timing out, rejecting the key, a server error) is skipped for
    ``cooldown_seconds`` and the next tier answers. A refusal is not retried elsewhere. A tier with
    ``privilege: minimal`` is never given tools and only takes the tasks in MINIMAL_PURPOSES.
    """

    def __init__(self, cfg: LLMConfig, store: Store | None = None, fallbacks: list[LLMConfig] | None = None):
        self.store = store
        self.fallbacks: list[LLMConfig] = list(fallbacks or [])
        self.reconfigure(cfg)

    def reconfigure(self, cfg: LLMConfig, fallbacks: list[LLMConfig] | None = None) -> None:
        """Switch provider, model or key at runtime (settings page); ``fallbacks`` None keeps the current ones."""
        self.cfg = cfg
        if fallbacks is not None:
            self.fallbacks = list(fallbacks)
        chain = [cfg, *self.fallbacks]
        self.tiers = [_Tier(c, self.store, i) for i, c in enumerate(chain) if c.enabled]
        self._down_until: dict[int, float] = {}
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.last_served: str | None = None

    # -- compatibility with the single-model client ------------------------------------

    @property
    def primary(self) -> _Tier | None:
        return self.tiers[0] if self.tiers else None

    @property
    def _anthropic(self):  # tests swap the SDK client of the first tier
        return self.primary._anthropic if self.primary else None

    @_anthropic.setter
    def _anthropic(self, value) -> None:
        if self.primary:
            self.primary._anthropic = value

    @property
    def is_claude(self) -> bool:
        return bool(self.primary and self.primary.is_claude)

    @property
    def claude_model(self) -> str:
        return self.primary.claude_model if self.primary else CLAUDE_DEFAULT

    @property
    def available(self) -> bool:
        return bool(self.tiers)

    @property
    def label(self) -> str:
        if not self.tiers:
            return "none"
        return " → ".join(t.label for t in self.tiers)

    # -- calls ------------------------------------------------------------------------

    def complete(self, messages: list[dict[str, Any]], *, purpose: str, cluster_id: str | None = None,
                 temperature: float | None = None, max_tokens: int | None = None,
                 tools: list[dict[str, Any]] | None = None, json_mode: bool = False) -> LLMReply:
        if not self.tiers:
            raise LLMError("No LLM configured")
        allowed = [t for t in self.tiers if t.allows(purpose, tools)]
        if not allowed:
            raise LLMError("No model tier may take this task (tool use needs a tier with privilege: full)")
        now = time.monotonic()
        with self._lock:
            ready = [t for t in allowed if self._down_until.get(t.index, 0) <= now]
        errors: list[str] = []
        for tier in ready or allowed:  # all cooling down: try them anyway rather than fail outright
            try:
                reply = tier.complete(messages, purpose=purpose, cluster_id=cluster_id, temperature=temperature,
                                      max_tokens=max_tokens, tools=tools, json_mode=json_mode)
            except LLMRefused:
                self.last_error = tier.last_error
                raise
            except LLMError as exc:
                errors.append(str(exc) if str(exc).startswith(tier.name) else f"{tier.name}: {exc}")
                with self._lock:
                    self._down_until[tier.index] = time.monotonic() + max(0, tier.cfg.cooldown_seconds)
                if len(self.tiers) > 1:
                    log.warning("Model tier %s failed (%s); trying the next one", tier.name, str(exc)[:200])
                continue
            with self._lock:
                self._down_until.pop(tier.index, None)
            self.last_error = None
            self.last_served = tier.name
            if errors:
                reply.fell_back_from = [e.split(":", 1)[0] for e in errors]
            return reply
        held_back = len(allowed) < len(self.tiers)
        self.last_error = " | ".join(errors) + (" (minimal-privilege tiers are not used for tool use)"
                                                if held_back and tools else "")
        raise LLMError(self.last_error)

    def ping(self, cfg: LLMConfig | None = None) -> dict[str, Any]:
        """One tiny real call with ``cfg`` (or each tier of the live chain); the live client is not changed."""
        if cfg is None and len(self.tiers) > 1:
            results = [{"tier": t.name, **_ping_one(t.cfg)} for t in self.tiers]
            first_ok = next((r for r in results if r["ok"]), None)
            return {"ok": first_ok is not None,
                    "detail": ("; ".join(f"{r['tier']}: {'ok' if r['ok'] else r['detail']}" for r in results)),
                    "latency_ms": first_ok["latency_ms"] if first_ok else None,
                    "model": first_ok["model"] if first_ok else None, "tiers": results}
        return _ping_one(cfg if cfg is not None else self.cfg)

    def status(self) -> list[dict[str, Any]]:
        """Each tier of the chain: whether it is in use, cooling down after a failure, or switched off."""
        now = time.monotonic()
        out = []
        live = {t.index: t for t in self.tiers}
        for i, c in enumerate([self.cfg, *self.fallbacks]):
            t = live.get(i)
            wait = max(0.0, self._down_until.get(i, 0) - now) if t else 0.0
            out.append({
                "index": i, "name": c.tier_name, "provider": c.provider,
                "model": (t.label if t else c.model) or None,
                "privilege": "minimal" if c.privilege == "minimal" else "full",
                "state": "disabled" if t is None else ("cooling_down" if wait > 0 else "ready"),
                "retry_in_s": round(wait) if wait else 0,
                "last_error": t.last_error if t else None,
                "last_ok": datetime.fromtimestamp(t.last_ok, tz=timezone.utc).isoformat() if t and t.last_ok
                else None,
                "calls": t.calls if t else 0, "failures": t.failures if t else 0,
                "tls": ("custom CA" if c.ca_bundle else ("verified" if c.verify_tls else "NOT verified"))
                if c.provider == "openai_compatible" else None,
            })
        return out


GATEWAY_PATHS = ("", "/v1", "/litellm", "/litellm/v1")


def gateway_key(cfg: LLMConfig) -> str:
    return cfg.api_key or env_value("ELA_GENAILAB_API_KEY") or "-"


def tls_verify(cfg: LLMConfig) -> Any:
    """What httpx should trust: the OS certificate store (``ca_bundle: system``), a CA file, or nothing
    (``verify_tls: false``, for a lab gateway only)."""
    if cfg.ca_bundle and cfg.ca_bundle.strip().lower() in ("system", "os", "windows"):
        try:
            import ssl

            import truststore
        except ImportError as exc:
            raise LLMError("ca_bundle: system needs the truststore package: pip install truststore") from exc
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if cfg.ca_bundle:
        return cfg.ca_bundle
    if not cfg.verify_tls:
        log.warning("TLS certificate checks are OFF for %s (%s); prefer ca_bundle: system", cfg.tier_name,
                    cfg.api_base)
    return bool(cfg.verify_tls)


def gateway_candidates(api_base: str) -> list[str]:
    """The configured base first, then the usual places an OpenAI-compatible API sits on a gateway."""
    base = (api_base or "").rstrip("/")
    root = base
    for suffix in sorted(GATEWAY_PATHS, key=len, reverse=True):
        if suffix and root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    out = [base] + [root + p for p in GATEWAY_PATHS]
    return list(dict.fromkeys(u for u in out if u))


def discover_gateway(cfg: LLMConfig, timeout: float = 10.0) -> dict[str, Any]:
    """Find where the gateway serves the OpenAI API (GET <base>/models) and which model names it offers."""
    import httpx

    tried: list[dict[str, Any]] = []
    try:
        verify = tls_verify(cfg)
    except LLMError as exc:
        return {"api_base": None, "models": None, "tried": [], "error": str(exc)}
    headers = {"Authorization": f"Bearer {gateway_key(cfg)}", "Accept": "application/json"}
    with httpx.Client(verify=verify, timeout=timeout, follow_redirects=False) as http:
        for base in gateway_candidates(cfg.api_base or ""):
            try:
                r = http.get(base + "/models", headers=headers)
            except httpx.HTTPError as exc:
                cause = str(exc)
                tried.append({"url": base + "/models", "error": "certificate not trusted" if "CERTIFICATE_VERIFY" in
                              cause else type(exc).__name__})
                continue
            tried.append({"url": base + "/models", "status": r.status_code})
            if r.status_code == 200:
                try:
                    data = r.json()
                except ValueError:
                    continue  # an HTML page (the gateway's home page), not the API
                if isinstance(data, dict) and isinstance(data.get("data"), list):
                    models = sorted(str(m.get("id")) for m in data["data"] if isinstance(m, dict) and m.get("id"))
                    return {"api_base": base, "models": models, "tried": tried}
            if r.status_code in (401, 403):  # the API is here; the key is the problem
                return {"api_base": base, "models": None, "tried": tried,
                        "error": f"the gateway answered {r.status_code}: check the API key"}
    return {"api_base": None, "models": None, "tried": tried}


def _ping_one(cfg: LLMConfig) -> dict[str, Any]:
    if not cfg.enabled:
        return {"ok": True, "detail": "Evidence mode: no model is called.", "latency_ms": None, "model": "none"}
    probe = _Tier(cfg, None)
    t0 = time.perf_counter()
    try:
        reply = probe.complete([{"role": "user", "content": "Reply with the single word: ready"}],
                               purpose="ping", max_tokens=20)
    except LLMError as exc:
        return {"ok": False, "detail": str(exc), "latency_ms": None, "model": probe.label}
    return {"ok": True, "detail": f"Model answered: {reply.text.strip()[:60]!r}",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "model": probe.label}


def _plain(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenAI-format messages without our private keys (such as the Claude content kept for replay)."""
    return [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]


def _from_openai_response(resp: Any) -> LLMReply:
    choice = resp.choices[0].message
    usage = getattr(resp, "usage", None)
    usage_p = int(getattr(usage, "prompt_tokens", 0) or 0)
    usage_c = int(getattr(usage, "completion_tokens", 0) or 0)
    tool_calls = None
    if getattr(choice, "tool_calls", None):
        tool_calls = [{"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
                      for tc in choice.tool_calls]
    message: dict[str, Any] = {"role": "assistant", "content": choice.content or ""}
    if tool_calls:
        message["tool_calls"] = [{"id": t["id"], "type": "function",
                                  "function": {"name": t["name"], "arguments": t["arguments"]}} for t in tool_calls]
    return LLMReply(choice.content or "", usage_p, usage_c, tool_calls, message)


def _gateway_error(name: str, exc: Exception) -> str:
    import openai

    if isinstance(exc, openai.AuthenticationError):
        return f"{name} rejected the API key (check ELA_GENAILAB_API_KEY or the key in settings)"
    if isinstance(exc, openai.PermissionDeniedError):
        return access_hint(str(exc.message), None, None, name) or f"{name}: this key may not use that model"
    if isinstance(exc, openai.NotFoundError):
        return f"{name}: unknown model or wrong api_base (the gateway answered 404)"
    if isinstance(exc, openai.RateLimitError):
        return f"{name}: rate limit reached"
    if isinstance(exc, openai.APITimeoutError):
        return f"{name}: no answer within the timeout"
    if isinstance(exc, openai.APIConnectionError):
        cause = exc.__cause__ or exc.__context__
        if cause is not None and "CERTIFICATE_VERIFY_FAILED" in str(cause):
            return (f"{name}: Python does not trust the gateway's TLS certificate; set ca_bundle: system to use "
                    f"the Windows certificate store (the one your browser trusts), or a CA file path")
        return f"{name}: cannot reach the gateway (network, VPN or proxy)"
    if isinstance(exc, openai.APIStatusError):
        return (access_hint(str(exc.message), None, None, name)
                or f"{name}: gateway error {exc.status_code}: {str(exc.message)[:300]}")
    return f"{name}: {type(exc).__name__}: {str(exc)[:300]}"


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


_ALLOWED_RX = re.compile(r"models\s*=\s*\[([^\]]*)\]?", re.I)


def allowed_models(message: str) -> list[str]:
    """Model names a LiteLLM gateway says this key may use ("key not allowed to access model ... models=[...]")."""
    m = _ALLOWED_RX.search(message or "")
    return re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)) if m else []


def access_hint(message: str, cfg: Any = None, model: str | None = None, name: str | None = None) -> str | None:
    """A plain answer for 'this key may not use this model': the full list of models it may use, and the
    provider to pick when a gateway address was put under the Claude provider."""
    if "not allowed to access model" not in (message or "").lower():
        return None
    allowed = [m for m in allowed_models(message) if "embedding" not in m]
    who = f"{name}: " if name else ""
    text = f"{who}this API key may not use model {model!r}." if model else f"{who}this API key may not use that model."
    if allowed:
        text += " Models this key can use: " + ", ".join(allowed[:40]) + ". Put one of them in Model."
    base = str(getattr(cfg, "api_base", "") or "") if cfg is not None else ""
    if cfg is not None and getattr(cfg, "provider", "") == "anthropic" and base and "anthropic.com" not in base:
        text += (" This address is a gateway (LiteLLM), not the Claude API: set Provider to "
                 "'OpenAI-compatible gateway (e.g. GenAI Lab)'. Keep Claude (Anthropic API) for your own Claude key "
                 "with an empty Base URL.")
    return text
