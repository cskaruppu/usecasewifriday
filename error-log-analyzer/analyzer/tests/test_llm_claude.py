"""Claude through the Anthropic SDK, and the settings helpers (no network: the SDK client is faked)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from error_log_analyzer.agent.llm import (
    PROVIDERS, LLMClient, LLMError, list_ollama_models, to_claude_messages, to_claude_tool,
)
from error_log_analyzer.config import LLMConfig
from error_log_analyzer.store import Store


class _Block(SimpleNamespace):
    def model_dump(self, mode="python", exclude_none=False):
        return {k: v for k, v in vars(self).items() if not (exclude_none and v is None)}


class _FakeClaude:
    def __init__(self, content, stop_reason="end_turn"):
        self.calls = []
        self.resp = SimpleNamespace(content=content, stop_reason=stop_reason, stop_details=None,
                                    usage=SimpleNamespace(input_tokens=120, output_tokens=30))
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.calls.append(params)
        return self.resp


def _client(tmp_path, fake, **cfg):
    c = LLMClient(LLMConfig(provider="anthropic", api_key="test-key", **cfg), Store(tmp_path / "s.db"))
    c._anthropic = fake
    return c


def test_claude_call_uses_messages_api_shape(tmp_path):
    fake = _FakeClaude([_Block(type="thinking", thinking="", signature="sig"), _Block(type="text", text='{"a": 1}')])
    c = _client(tmp_path, fake, model="anthropic/claude-opus-5-5")
    reply = c.complete([{"role": "system", "content": "Be precise."}, {"role": "user", "content": "Diagnose"}],
                       purpose="guide", cluster_id="tpl-1", temperature=0.8)
    p = fake.calls[0]
    assert p["model"] == "claude-opus-5-5" and p["system"] == "Be precise."
    assert p["messages"] == [{"role": "user", "content": "Diagnose"}]
    assert "temperature" not in p and "thinking" not in p  # sampling params are not accepted; thinking is adaptive
    assert p["output_config"] == {"effort": "high"} and p["max_tokens"] >= 16000
    assert p["fallbacks"] == "default" and p["betas"] == ["server-side-fallback-2026-07-01"]
    assert reply.text == '{"a": 1}' and reply.tokens == 150
    assert reply.message["_claude_content"][0]["type"] == "thinking"  # replayed unchanged next turn
    row = c.store.one("SELECT * FROM llm_usage")
    assert row["model"] == "anthropic/claude-opus-5-5" and row["prompt_tokens"] == 120 and row["ok"] == 1
    assert c.label == "claude-opus-5-5"


def test_short_purposes_use_low_effort_and_room_for_thinking(tmp_path):
    fake = _FakeClaude([_Block(type="text", text="Resource")])
    c = _client(tmp_path, fake, fallbacks=False)
    c.complete([{"role": "user", "content": "Category?"}], purpose="classify", max_tokens=20)
    p = fake.calls[0]
    assert p["output_config"] == {"effort": "low"} and p["max_tokens"] == 2048
    assert "fallbacks" not in p and p["model"] == "claude-opus-5-5"  # default model when none is set


def test_tool_calls_round_trip(tmp_path):
    fake = _FakeClaude([_Block(type="tool_use", id="tu_1", name="search_logs", input={"service": "payments-api"})],
                       stop_reason="tool_use")
    c = _client(tmp_path, fake)
    tool = {"type": "function", "function": {"name": "search_logs", "description": "Search",
                                             "parameters": {"type": "object", "properties": {}}}}
    reply = c.complete([{"role": "user", "content": "What failed?"}], purpose="ask", tools=[tool])
    assert fake.calls[0]["tools"] == [to_claude_tool(tool)]
    assert reply.tool_calls == [{"id": "tu_1", "name": "search_logs", "arguments": json.dumps({"service": "payments-api"})}]
    history = [{"role": "user", "content": "What failed?"}, reply.message,
               {"role": "tool", "tool_call_id": "tu_1", "content": "3 rows"},
               {"role": "tool", "tool_call_id": "tu_2", "content": "0 rows"}]
    _, conv = to_claude_messages(history)
    assert conv[1] == {"role": "assistant", "content": reply.message["_claude_content"]}
    assert conv[2]["role"] == "user" and [b["tool_use_id"] for b in conv[2]["content"]] == ["tu_1", "tu_2"]


def test_openai_style_assistant_turn_is_converted():
    _, conv = to_claude_messages([{"role": "user", "content": "q"}, {"role": "assistant", "content": "",
                                  "tool_calls": [{"id": "c1", "function": {"name": "kb", "arguments": '{"q": "x"}'}}]}])
    assert conv[1]["content"] == [{"type": "tool_use", "id": "c1", "name": "kb", "input": {"q": "x"}}]


def test_refusal_becomes_an_llm_error(tmp_path):
    c = _client(tmp_path, _FakeClaude([], stop_reason="refusal"))
    with pytest.raises(LLMError, match="declined"):
        c.complete([{"role": "user", "content": "x"}], purpose="guide")
    assert c.store.one("SELECT ok FROM llm_usage")["ok"] == 0


def test_ping_without_a_model_is_evidence_mode():
    assert LLMClient(LLMConfig()).ping()["detail"].startswith("Evidence mode")
    assert {p["provider"] for p in PROVIDERS} >= {"anthropic", "ollama", "none"}
    assert LLMConfig(provider="anthropic").enabled  # model defaults to the current Claude model


def test_reconfigure_switches_provider(tmp_path):
    c = LLMClient(LLMConfig(provider="ollama", model="ollama/llama3.1:8b"))
    c.reconfigure(LLMConfig(provider="anthropic", model="claude-sonnet-5-5"))
    assert c.is_claude and c.label == "claude-sonnet-5-5"


def test_list_ollama_models():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"models": [{"name": "llama3.1:8b"}, {"name": "qwen2.5:7b"}]}).encode()
            self.send_response(200 if self.path == "/api/tags" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert list_ollama_models(f"http://127.0.0.1:{srv.server_port}") == ["ollama/llama3.1:8b", "ollama/qwen2.5:7b"]
    finally:
        srv.shutdown()
