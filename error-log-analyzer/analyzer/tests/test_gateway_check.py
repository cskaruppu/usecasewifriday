"""Automated gateway check against a fake LiteLLM proxy that serves its API under /litellm/v1."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from error_log_analyzer.config import load_settings
from error_log_analyzer.ops.gateway_check import best_model, chat_models, gateway_check

KEY = "sk-test-gateway"
ALLOWED = ["azure/genailab-maas-gpt-4.1", "azure/genailab-maas-gpt-4.1-mini", "azure/genailab-maas-text-embedding-3-large"]


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return self.headers.get("Authorization") == f"Bearer {KEY}"

    def do_GET(self):
        if self.path == "/litellm/v1/models":
            if not self._authed():
                return self._send(401, {"error": {"message": "invalid key"}})
            return self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in ALLOWED]})
        self._send(404, {"detail": "Not Found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path != "/litellm/v1/chat/completions":
            return self._send(404, {"detail": "Not Found"})
        if body.get("model") not in ALLOWED:
            return self._send(403, {"error": {"message": f"key not allowed to access model. This key can only "
                                                         f"access models={ALLOWED}"}})
        self._send(200, {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": "ready"}}],
                         "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}})


@pytest.fixture()
def proxy():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture()
def env(monkeypatch):
    for v in ("ELA_GENAILAB_API_KEY", "ELA_GENAILAB_MODEL", "ELA_GENAILAB_BASE", "ELA_GENAILAB_TLS", "ELA_GENAILAB_OFF",
              "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(v, "x")  # recorded, so the test's own changes are undone afterwards
        monkeypatch.delenv(v)
    return monkeypatch


def test_finds_path_lists_models_and_swaps_a_model_the_key_may_not_use(proxy, env):
    env.setenv("ELA_GENAILAB_API_KEY", KEY)
    res = gateway_check(model="claude-opus-5-5", api_base=proxy, timeout=5)
    assert res["ok"], res["steps"]
    assert res["api_base"] == proxy + "/litellm/v1"
    assert res["models"] == ALLOWED[:2]  # embeddings are not chat models
    assert res["model"] == "azure/genailab-maas-gpt-4.1"
    assert "not allowed" in res["steps"][4]["detail"]
    assert "ready" in res["steps"][-1]["detail"]
    assert KEY not in json.dumps(res)


def test_fix_saves_settings_that_the_next_start_uses(proxy, env, tmp_path):
    env.setenv("ELA_GENAILAB_API_KEY", KEY)
    res = gateway_check(api_base=proxy, fix=True, timeout=5)
    assert res["ok"] and res["steps"][-1]["title"] == "Saved and applied"
    s = load_settings("config/sample.yaml")
    assert (s.llm.provider, s.llm.api_base, s.llm.model) == ("openai_compatible", proxy + "/litellm/v1",
                                                             "azure/genailab-maas-gpt-4.1")


def test_missing_key_and_wrong_key(proxy, env):
    res = gateway_check(api_base=proxy, timeout=5)
    assert not res["ok"] and "not set" in res["steps"][0]["detail"]
    env.setenv("ELA_GENAILAB_API_KEY", "wrong")
    res = gateway_check(api_base=proxy, timeout=5)
    assert not res["ok"] and res["steps"][-1]["title"] == "Key accepted"


def test_model_preference():
    assert best_model(chat_models(["azure/x-gpt-4.1-mini", "azure/x-gpt-4.1", "azure/x-text-embedding-3"])) \
        == "azure/x-gpt-4.1"
    assert best_model(["azure_ai/Claude Opus 4.6", "azure/x-gpt-4.1"]) == "azure_ai/Claude Opus 4.6"
