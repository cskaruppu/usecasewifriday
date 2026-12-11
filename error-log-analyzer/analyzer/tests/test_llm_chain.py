"""The model chain: an OpenAI-compatible gateway first, then Claude, then a minimal-privilege local model.

A local HTTP server stands in for the gateway and the Claude SDK client is faked, so nothing leaves the machine.
"""

import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from error_log_analyzer.agent.llm import LLMClient, LLMError, LLMRefused, _Tier
from error_log_analyzer.config import LLMConfig, Settings
from error_log_analyzer.store import Store

TOOL = {"type": "function", "function": {"name": "search_logs", "description": "Search",
                                         "parameters": {"type": "object", "properties": {}}}}


class Gateway:
    """Answers POST /chat/completions like an OpenAI-compatible gateway."""

    def __init__(self, reply="ready", reject_temperature=False, status=200):
        self.requests: list[dict] = []
        gw = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                gw.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if reject_temperature and "temperature" in body:
                    code, out = 400, {"error": {"message": "temperature is not supported for this model",
                                                "type": "invalid_request_error"}}
                elif status != 200:
                    code, out = status, {"error": {"message": "upstream unavailable"}}
                else:
                    code, out = 200, {"id": "c1", "object": "chat.completion", "created": 0, "model": body["model"],
                                      "choices": [{"index": 0, "finish_reason": "stop",
                                                   "message": {"role": "assistant", "content": reply}}],
                                      "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}}
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def gateway():
    gw = Gateway()
    yield gw
    gw.close()


def gw_cfg(url, **kw):
    return LLMConfig(provider="openai_compatible", name="genailab", model="azure_ai/Claude Opus 4.6", api_base=url,
                     api_key="test-gateway-key", timeout_seconds=5, **kw)


def dead_url():
    srv = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = srv.server_port
    srv.server_close()  # nothing listens here now
    return f"http://127.0.0.1:{port}"


class FakeClaude:
    def __init__(self, text="from claude", stop_reason="end_turn"):
        self.calls = 0
        self.resp = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text, model_dump=lambda **k: {"type": "text", "text": text})],
            stop_reason=stop_reason, stop_details=None, usage=SimpleNamespace(input_tokens=5, output_tokens=2))
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.calls += 1
        return self.resp


CLAUDE = LLMConfig(provider="anthropic", name="claude", api_key="test-claude-key")


def test_gateway_is_called_like_the_openai_sdk(gateway, tmp_path):
    c = LLMClient(gw_cfg(gateway.url), Store(tmp_path / "s.db"))
    reply = c.complete([{"role": "user", "content": "Hi", "_claude_content": ["dropped"]}], purpose="rca")
    req = gateway.requests[0]
    assert req["path"] == "/chat/completions" and req["auth"] == "Bearer test-gateway-key"
    assert req["body"]["model"] == "azure_ai/Claude Opus 4.6"  # sent verbatim
    assert req["body"]["messages"] == [{"role": "user", "content": "Hi"}]  # private keys stripped
    assert reply.text == "ready" and reply.tokens == 14 and reply.tier == "genailab"
    assert reply.model == "azure_ai/Claude Opus 4.6" and c.label == "azure_ai/Claude Opus 4.6"
    assert c.store.one("SELECT model, ok FROM llm_usage") == {"model": "azure_ai/Claude Opus 4.6", "ok": 1}


def test_temperature_is_dropped_when_the_model_rejects_it(tmp_path):
    gw = Gateway(reject_temperature=True)
    try:
        c = LLMClient(gw_cfg(gw.url))
        assert c.complete([{"role": "user", "content": "x"}], purpose="rca").text == "ready"
        c.complete([{"role": "user", "content": "y"}], purpose="rca")
        assert ["temperature" in r["body"] for r in gw.requests] == [True, False, False]  # remembered
    finally:
        gw.close()


def test_falls_back_to_claude_when_the_gateway_is_down_then_skips_it(tmp_path):
    c = LLMClient(gw_cfg(dead_url()), Store(tmp_path / "s.db"), fallbacks=[CLAUDE])
    fake = FakeClaude()
    c.tiers[1]._anthropic = fake
    reply = c.complete([{"role": "user", "content": "x"}], purpose="rca")
    assert reply.text == "from claude" and reply.tier == "claude" and reply.fell_back_from == ["genailab"]
    status = {s["name"]: s for s in c.status()}
    assert status["genailab"]["state"] == "cooling_down" and status["genailab"]["failures"] == 1
    assert "cannot reach" in status["genailab"]["last_error"]
    assert status["claude"]["state"] == "ready" and status["claude"]["last_ok"]
    # while the gateway cools down it is not tried at all
    c.complete([{"role": "user", "content": "y"}], purpose="rca")
    assert c.tiers[0].calls == 1 and fake.calls == 2
    rows = c.store.query("SELECT model, ok FROM llm_usage ORDER BY id")
    assert rows[0]["ok"] == 0 and "fallback 1: claude" in rows[1]["model"]
    assert c.label == "azure_ai/Claude Opus 4.6 → claude-opus-5-5"


def test_a_gateway_server_error_also_falls_back(tmp_path):
    gw = Gateway(status=503)
    try:
        c = LLMClient(gw_cfg(gw.url), fallbacks=[CLAUDE])
        c.tiers[1]._anthropic = FakeClaude()
        assert c.complete([{"role": "user", "content": "x"}], purpose="rca").tier == "claude"
    finally:
        gw.close()


def test_a_refusal_is_not_retried_on_another_model(tmp_path):
    c = LLMClient(CLAUDE, fallbacks=[gw_cfg(dead_url())])
    c.tiers[0]._anthropic = FakeClaude(stop_reason="refusal")
    with pytest.raises(LLMRefused):
        c.complete([{"role": "user", "content": "x"}], purpose="rca")
    assert c.tiers[1].calls == 0


def test_minimal_privilege_tier_never_gets_tools(gateway):
    local = gw_cfg(gateway.url, privilege="minimal").model_copy(update={"name": "local"})
    c = LLMClient(gw_cfg(dead_url()), fallbacks=[local])
    with pytest.raises(LLMError, match="cannot reach.*not used for tool use"):
        c.complete([{"role": "user", "content": "x"}], purpose="ask", tools=[TOOL])
    assert gateway.requests == []  # the local model was not asked
    only_local = LLMClient(local)
    with pytest.raises(LLMError, match="tool use needs"):
        only_local.complete([{"role": "user", "content": "x"}], purpose="ask", tools=[TOOL])
    # advisory work (a guide draft, a report) may go to it, and is marked minimal
    reply = c.complete([{"role": "user", "content": "x"}], purpose="rca")
    assert reply.tier == "local" and reply.privilege == "minimal"
    assert c.complete([{"role": "user", "content": "x"}], purpose="report:daily health report").tier == "local"
    assert not c.tiers[1].allows("ask", None)


def test_tls_settings_reach_the_http_client(tmp_path):
    off = _Tier(gw_cfg("https://gateway.example", verify_tls=False))
    ctx = off._gateway()._client._transport._pool._ssl_context
    assert ctx.verify_mode == ssl.CERT_NONE
    on = _Tier(gw_cfg("https://gateway.example"))
    assert on._gateway()._client._transport._pool._ssl_context.verify_mode == ssl.CERT_REQUIRED
    status = LLMClient(gw_cfg("https://gateway.example", verify_tls=False)).status()[0]
    assert status["tls"] == "NOT verified"


def test_ping_reports_every_tier(gateway):
    c = LLMClient(gw_cfg(dead_url()), fallbacks=[gw_cfg(gateway.url).model_copy(update={"name": "second"})])
    out = c.ping()
    assert out["ok"] and [t["ok"] for t in out["tiers"]] == [False, True] and out["model"] == "azure_ai/Claude Opus 4.6"


def test_settings_accept_a_fallback_chain():
    s = Settings.model_validate({"llm": {"provider": "openai_compatible", "model": "azure_ai/Claude Opus 4.6",
                                         "api_base": "https://gateway.example", "api_key": "k"},
                                 "llm_fallbacks": [{"provider": "anthropic", "name": "claude"},
                                                   {"provider": "ollama", "model": "ollama/llama3.1:8b",
                                                    "privilege": "minimal", "name": "local"}]})
    c = LLMClient(s.llm, fallbacks=s.llm_fallbacks)
    assert [t.name for t in c.tiers] == ["openai_compatible", "claude", "local"]
    assert [x["privilege"] for x in c.status()] == ["full", "full", "minimal"]


def test_claude_without_a_key_is_a_tier_failure_not_a_crash(gateway, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    c = LLMClient(LLMConfig(provider="anthropic", name="claude"), fallbacks=[gw_cfg(gateway.url)])
    try:
        reply = c.complete([{"role": "user", "content": "x"}], purpose="rca")
    except LLMError:  # an SDK that finds a credential profile on disk still fails over or raises cleanly
        pytest.skip("credentials found elsewhere on this machine")
    assert reply.tier == "genailab"
