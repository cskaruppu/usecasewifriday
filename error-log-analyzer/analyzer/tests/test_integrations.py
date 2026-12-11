"""Integrations page backend: catalog, test, save/apply/persist, delete, start-up merge, AI model settings.

HTTP is faked with respx; nothing reaches the internet.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient

from error_log_analyzer.api.main import create_app
from error_log_analyzer.config import load_settings
from error_log_analyzer.ops import llm_settings

from tests.conftest import KB

SECRET = "pl41n-s3cret-value-9876"
ES = "https://es.example.com:9200"
SPLUNK = "https://splunk.example.com:8089"
WEBHOOK = ("https://prod-01.westeurope.logic.azure.com:443/workflows/abc123/triggers/manual/paths/invoke"
           "?api-version=2016-06-01&sp=%2Ftriggers&sv=1.0&sig=TopSecretSignature0123456789")


@pytest.fixture(autouse=True)
def clean_env():
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def api(settings, tmp_path):
    settings.integrations_file = str(tmp_path / "integrations.yaml")
    app = create_app(settings, start_background=False)
    with TestClient(app) as client:
        yield client


def login(client, user):
    r = client.post("/auth/login", json={"username": user, "password": f"{user}-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def engine_of(api):
    return api.app.state.engine


def file_text(tmp_path) -> str:
    p = tmp_path / "integrations.yaml"
    return p.read_text(encoding="utf-8") if p.exists() else ""


# -- catalog ----------------------------------------------------------------------------


def test_catalog_is_admin_only_and_covers_every_platform(api):
    assert api.get("/integrations/catalog", headers=login(api, "engineer")).status_code == 403
    cat = api.get("/integrations/catalog", headers=login(api, "admin")).json()
    kinds = {(c["kind"], c["type"]) for c in cat}
    assert {("source", "splunk"), ("source", "elasticsearch"), ("source", "loki"), ("source", "servicenow"),
            ("source", "http"), ("source", "file"), ("knowledge", "servicenow"), ("handoff", "servicenow_ticket"),
            ("handoff", "teams")} <= kinds
    by = {(c["kind"], c["type"]): c for c in cat}
    assert by[("source", "elasticsearch")]["title"] == "Elasticsearch / ELK / OpenSearch"
    for c in cat:
        assert c["title"] and c["description"] and c["docs"] and c["fields"]
        for f in c["fields"]:
            assert set(f) >= {"key", "label", "type", "required", "default", "secret", "help"}
            assert f["type"] in ("text", "password", "number", "bool", "list", "select")
            if f["secret"]:
                assert f["type"] == "password"
            if f["type"] == "select":
                assert f["options"]
    for t in ("splunk", "elasticsearch", "loki", "servicenow", "http", "file"):
        keys = {f["key"] for f in by[("source", t)]["fields"]}
        assert {"client", "cloud", "levels"} <= keys
    for t in ("splunk", "elasticsearch", "loki"):
        assert "web_url" in {f["key"] for f in by[("source", t)]["fields"]}
    secrets = {f["key"] for f in by[("source", "elasticsearch")]["fields"] if f["secret"]}
    assert secrets == {"api_key", "password", "token"}
    assert next(f for f in by[("handoff", "teams")]["fields"] if f["key"] == "webhook_url")["secret"]


# -- test ----------------------------------------------------------------------------------


@respx.mock
def test_test_endpoint_builds_a_throwaway_connector_and_saves_nothing(api, tmp_path):
    admin = login(api, "admin")
    route = respx.get(f"{SPLUNK}/services/server/info").mock(return_value=httpx.Response(
        200, json={"entry": [{"content": {"version": "9.3.1", "serverName": "sh1"}}]}))
    r = api.post("/integrations/test", headers=admin, json={
        "kind": "source", "type": "splunk", "config": {"url": SPLUNK, "token": SECRET, "index": "app_logs"}})
    assert r.status_code == 200 and r.json()["ok"] and "9.3.1" in r.json()["detail"]
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {SECRET}"
    assert SECRET not in r.text and not file_text(tmp_path)
    assert "splunk" not in engine_of(api).sources
    respx.get(f"{SPLUNK}/services/server/info").mock(return_value=httpx.Response(401, json={}))
    r = api.post("/integrations/test", headers=admin, json={
        "kind": "source", "type": "splunk", "config": {"url": SPLUNK, "token": SECRET}})
    assert not r.json()["ok"] and "401" in r.json()["detail"] and SECRET not in r.text
    r = api.post("/integrations/test", headers=admin, json={"kind": "source", "type": "splunk", "config": {}})
    assert not r.json()["ok"] and "required" in r.json()["detail"]
    audit = api.get("/audit", headers=admin).json()
    assert any(a["action"] == "integration_test" for a in audit) and SECRET not in json.dumps(audit)


@respx.mock
def test_test_handoff_targets_read_only(api):
    admin = login(api, "admin")
    users = respx.get("https://dev99999.service-now.com/api/now/table/sys_user").mock(
        return_value=httpx.Response(200, json={"result": [{"sys_id": "x"}]}))
    r = api.post("/integrations/test", headers=admin, json={
        "kind": "handoff", "type": "servicenow_ticket",
        "config": {"instance": "dev99999", "username": "integration", "password": SECRET}})
    assert r.json()["ok"], r.text
    req = users.calls.last.request
    assert req.method == "GET" and req.url.params["sysparm_limit"] == "1"
    # Teams: only the URL shape is checked; nothing is posted
    teams = respx.post(url__startswith="https://prod-01.westeurope.logic.azure.com").mock(
        return_value=httpx.Response(202))
    r = api.post("/integrations/test", headers=admin, json={"kind": "handoff", "type": "teams",
                                                            "config": {"webhook_url": WEBHOOK}})
    assert r.json()["ok"] and not teams.called and "TopSecretSignature" not in r.text and "abc123" not in r.text
    r = api.post("/integrations/test", headers=admin, json={"kind": "handoff", "type": "teams",
                                                            "config": {"webhook_url": "http://example.com/x"}})
    assert not r.json()["ok"] and "https" in r.json()["detail"]


def test_unknown_types_and_bad_input_are_refused(api):
    admin = login(api, "admin")
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "mcp", "name": "m",
                                                       "config": {"command": "calc.exe"}})
    assert r.status_code == 400 and "config file" in r.json()["detail"]
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "bad name!",
                                                       "config": {"url": "http://loki:3100"}})
    assert r.status_code == 400
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {"url": "https://u:hunter22@loki.example.com"}})
    assert r.status_code == 400 and "password in a URL" in r.json()["detail"]
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {"url": "http://loki:3100", "max_rows": "lots"}})
    assert r.status_code == 400 and "number" in r.json()["detail"]
    r = api.post("/integrations", headers=admin, json={"kind": "knowledge", "type": "local", "name": "local-src",
                                                       "config": {"kb_dir": "x"}})
    assert r.status_code == 200
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "local-src",
                                                       "config": {"url": "http://loki:3100"}})
    assert r.status_code == 409  # a knowledge integration already has that name
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "x",
                                                       "config": {"url": "http://loki:3100", "password": "${A:-oops}"}})
    assert r.status_code == 400
    assert api.post("/integrations", headers=login(api, "sre"),
                    json={"kind": "source", "type": "loki", "name": "l", "config": {}}).status_code == 403


# -- save, apply, persist -------------------------------------------------------------------


@respx.mock
def test_save_source_applies_at_runtime_and_keeps_secrets_out_of_the_file(api, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    admin = login(api, "admin")
    r = api.post("/integrations", headers=admin, json={
        "kind": "source", "type": "elasticsearch", "name": "elk-prod", "enabled": True,
        "config": {"url": ES, "index": "logs-*", "api_key": SECRET, "client": "Acme Bank", "cloud": "Azure",
                   "levels": "WARN, ERROR", "max_rows": "500", "verify_tls": "true",
                   "web_url": "https://kibana.example.com"}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert SECRET not in r.text
    assert out["created"] and out["applied"] and out["saved_to"].endswith("integrations.yaml")
    assert out["secrets_to_persist"] == [{"env": "ELA_ELK_PROD_API_KEY", "field": "api_key",
                                          "powershell": 'setx ELA_ELK_PROD_API_KEY "<value you entered>"'}]
    assert os.environ["ELA_ELK_PROD_API_KEY"] == SECRET
    text = file_text(tmp_path)
    assert SECRET not in text and "${ELA_ELK_PROD_API_KEY}" in text
    saved = yaml.safe_load(text)["sources"][0]
    assert saved["levels"] == ["WARN", "ERROR"] and saved["max_rows"] == 500 and saved["verify_tls"] is True
    item = out["integration"]
    assert item["added_in_ui"] and item["origin"] == "ui" and item["config"]["api_key"] == "${ELA_ELK_PROD_API_KEY}"
    # the running engine polls it now, and stamps the source's client and cloud on its events
    e = engine_of(api)
    assert e.sources["elk-prod"].http.client.headers["Authorization"] == f"ApiKey {SECRET}"
    now = datetime.now(timezone.utc).isoformat()
    search = respx.post(url__regex=r"https://es\.example\.com:9200/logs-(\*|%2A)/_search.*").mock(
        return_value=httpx.Response(200, json={"hits": {"hits": [{"_source": {
            "@timestamp": now, "log": {"level": "ERROR"}, "service": {"name": "billing-api"},
            "message": "Payment gateway timed out after 30000 ms"}}]}}))
    assert e.poll_once().get("elk-prod") == 1 and search.called
    row = e.store.one("SELECT tenant, cloud FROM events WHERE source = 'elk-prod'")
    assert row == {"tenant": "Acme Bank", "cloud": "Azure"}
    listed = {i["name"]: i for i in api.get("/integrations", headers=admin).json()}
    assert listed["elk-prod"]["config"]["api_key"] == "${ELA_ELK_PROD_API_KEY}"
    assert listed["local"]["origin"] == "config" and not listed["local"]["added_in_ui"]
    assert SECRET not in json.dumps(listed)
    sources = api.get("/sources", headers=admin).json()
    assert any(s["name"] == "elk-prod" for s in sources) and SECRET not in json.dumps(sources)
    assert SECRET not in caplog.text
    assert SECRET not in json.dumps(api.get("/audit", headers=admin).json())


def test_update_keeps_masked_secrets_and_references(api, tmp_path):
    admin = login(api, "admin")
    os.environ["LOKI_PW"] = SECRET
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {"url": "http://loki:3100", "username": "u",
                                                                  "password": "${LOKI_PW}"}})
    assert r.status_code == 200 and r.json()["secrets_to_persist"] == [] and not r.json()["warnings"]
    assert "${LOKI_PW}" in file_text(tmp_path)
    assert engine_of(api).sources["loki"].config["password"] == SECRET
    shown = r.json()["integration"]["config"]
    assert shown["password"] == "${LOKI_PW}"
    # the UI sends back what it was shown, with one field changed
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {**shown, "tenant": "team-a"}})
    assert r.status_code == 200 and not r.json()["created"]
    saved = yaml.safe_load(file_text(tmp_path))["sources"]
    assert len(saved) == 1 and saved[0]["password"] == "${LOKI_PW}" and saved[0]["tenant"] == "team-a"
    # a literal typed over it moves to ELA_LOKI_PASSWORD; the mask keeps that on the next save
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {**shown, "password": "another-secret-1"}})
    assert r.json()["secrets_to_persist"][0]["env"] == "ELA_LOKI_PASSWORD"
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {**shown, "password": "********"}})
    assert r.status_code == 200 and yaml.safe_load(file_text(tmp_path))["sources"][0]["password"] == \
        "${ELA_LOKI_PASSWORD}"
    # a reference to an unset variable is stored with a warning
    r = api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                       "config": {"url": "http://loki:3100", "username": "u",
                                                                  "password": "${NOT_SET_ANYWHERE}"}})
    assert r.status_code == 200 and "NOT_SET_ANYWHERE" in r.json()["warnings"][0]
    assert "NOT_SET_ANYWHERE" in r.json()["integration"]["unset_env"]


def test_generic_http_auth_header_and_json_fields(api, tmp_path):
    admin = login(api, "admin")
    r = api.post("/integrations", headers=admin, json={
        "kind": "source", "type": "generic_http", "name": "datadog",
        "config": {"url": "https://api.datadoghq.com/api/v2/logs/events/search", "method": "POST",
                   "auth.type": "header", "auth.header_name": "DD-API-KEY", "auth.token": SECRET,
                   "headers": json.dumps({"DD-APPLICATION-KEY": "app-key-value-42"}),
                   "body": '{"filter": {"from": "{start_iso}"}}', "results_path": "data",
                   "field_map": {"message": "attributes.message"}}})
    assert r.status_code == 200, r.text
    text = file_text(tmp_path)
    assert SECRET not in text and "app-key-value-42" not in text
    saved = yaml.safe_load(text)["sources"][0]
    assert saved["type"] == "http" and saved["auth"] == {"type": "header", "header_name": "DD-API-KEY",
                                                         "token": "${ELA_DATADOG_AUTH_TOKEN}"}
    assert saved["headers"] == {"DD-APPLICATION-KEY": "${ELA_DATADOG_HEADERS_DD_APPLICATION_KEY}"}
    assert saved["body"] == {"filter": {"from": "{start_iso}"}} and saved["field_map"]["message"]
    assert {s["env"] for s in r.json()["secrets_to_persist"]} == {"ELA_DATADOG_AUTH_TOKEN",
                                                                  "ELA_DATADOG_HEADERS_DD_APPLICATION_KEY"}
    src = engine_of(api).sources["datadog"]
    assert src.http.client.headers["DD-API-KEY"] == SECRET
    assert src.http.client.headers["DD-APPLICATION-KEY"] == "app-key-value-42"


def test_knowledge_provider_is_loaded_and_removed(api, tmp_path):
    admin = login(api, "admin")
    kb = tmp_path / "extra-kb"
    kb.mkdir()
    (kb / "KB-7001.md").write_text(KB.replace("KB-9001", "KB-7001"), encoding="utf-8")
    e = engine_of(api)
    before = len(e.articles)
    r = api.post("/integrations", headers=admin, json={"kind": "knowledge", "type": "local", "name": "extra-kb",
                                                       "config": {"kb_dir": str(kb)}})
    assert r.status_code == 200 and r.json()["knowledge"]["articles"] == before + 1 and "KB-7001" in e.articles
    r = api.delete("/integrations/extra-kb", headers=admin)
    assert r.status_code == 200 and r.json()["removed"] == {"kind": "knowledge", "name": "extra-kb"}
    assert "KB-7001" not in e.articles and all(p.name != "extra-kb" for p in e.providers)
    assert "extra-kb" not in file_text(tmp_path)


def test_delete_ui_source_and_refuse_config_entries(api, tmp_path):
    admin = login(api, "admin")
    api.post("/integrations", headers=admin, json={"kind": "source", "type": "loki", "name": "loki",
                                                   "config": {"url": "http://loki:3100", "password": SECRET,
                                                              "username": "u"}})
    e = engine_of(api)
    assert "loki" in e.sources and os.environ.get("ELA_LOKI_PASSWORD") == SECRET
    r = api.delete("/integrations/loki", headers=admin)
    assert r.status_code == 200 and not r.json()["restored_from_config"]
    assert "loki" not in e.sources and all(s.get("name") != "loki" for s in e.settings.sources)
    assert "ELA_LOKI_PASSWORD" not in os.environ
    r = api.delete("/integrations/local", headers=admin)
    assert r.status_code == 409 and "config file" in r.json()["detail"]
    assert api.delete("/integrations/nope", headers=admin).status_code == 404


def test_handoff_targets_from_the_integrations_page(api, tmp_path):
    admin, viewer = login(api, "admin"), login(api, "viewer")
    targets = {t["target"]: t for t in api.get("/handoff/targets", headers=viewer).json()}
    assert not targets["servicenow"]["configured"] and not targets["teams"]["configured"]
    r = api.post("/integrations", headers=admin, json={
        "kind": "handoff", "type": "servicenow_ticket", "name": "ignored",
        "config": {"instance": "dev316857", "username": "ela.integration", "password": SECRET,
                   "assignment_group": "Service Desk", "assignment_group_map": '{"Payments Platform": "Payments SRE"}'}})
    assert r.status_code == 200, r.text
    assert r.json()["integration"]["name"] == "servicenow"
    assert r.json()["secrets_to_persist"][0]["env"] == "ELA_HANDOFF_SERVICENOW_PASSWORD"
    r = api.post("/integrations", headers=admin, json={"kind": "handoff", "type": "teams",
                                                       "config": {"webhook_url": WEBHOOK}})
    assert r.status_code == 200 and r.json()["secrets_to_persist"][0]["env"] == "ELA_HANDOFF_TEAMS_WEBHOOK_URL"
    text = file_text(tmp_path)
    assert SECRET not in text and "TopSecretSignature" not in text and "logic.azure.com" not in text
    data = yaml.safe_load(text)["handoff"]
    assert data["servicenow"]["assignment_group_map"] == {"Payments Platform": "Payments SRE"}
    e = engine_of(api)
    assert e.settings.handoff["servicenow"]["password"] == SECRET and e.settings.handoff["teams"]["webhook_url"] == WEBHOOK
    targets = {t["target"]: t for t in api.get("/handoff/targets", headers=viewer).json()}
    assert targets["servicenow"]["configured"] and targets["servicenow"]["detail"].startswith("dev316857.service-now.com")
    assert targets["teams"]["configured"] and "TopSecretSignature" not in json.dumps(targets)
    listed = [i for i in api.get("/integrations", headers=admin).json() if i["kind"] == "handoff"]
    assert {i["type"] for i in listed} == {"servicenow_ticket", "teams"}
    assert "TopSecretSignature" not in json.dumps(listed) and SECRET not in json.dumps(listed)
    r = api.delete("/integrations/teams?kind=handoff", headers=admin)
    assert r.status_code == 200 and "teams" not in e.settings.handoff


def test_load_settings_merges_the_integrations_file(tmp_path, monkeypatch):
    integ = tmp_path / "integrations.yaml"
    main = tmp_path / "main.yaml"
    main.write_text(yaml.safe_dump({
        "state_dir": str(tmp_path / "state"), "integrations_file": str(integ),
        "sources": [{"name": "a", "type": "file", "path": "x.log"}, {"name": "keep", "type": "file", "path": "k"}],
        "knowledge": [{"name": "local", "type": "local", "kb_dir": "data/kb"}],
        "handoff": {"teams": {"webhook_url": "${TEAMS_WEBHOOK_URL:-}"}},
        "llm": {"provider": "none", "temperature": 0.3}}))
    integ.write_text(yaml.safe_dump({
        "sources": [{"name": "a", "type": "file", "path": "y.log", "client": "Acme"},
                    {"name": "b", "type": "loki", "url": "http://loki:3100", "password": "${ELA_B_PASSWORD}"}],
        "handoff": {"servicenow": {"instance": "dev316857", "password": "${ELA_HANDOFF_SERVICENOW_PASSWORD}"}},
        "llm": {"provider": "ollama", "model": "test-model", "api_base": "http://localhost:11434",
                "api_key": "${ELA_LLM_API_KEY}"}}))
    monkeypatch.setenv("ELA_B_PASSWORD", SECRET)
    monkeypatch.setenv("ELA_HANDOFF_SERVICENOW_PASSWORD", "sn-secret")
    s = load_settings(main)
    assert [e["name"] for e in s.sources] == ["a", "keep", "b"]
    assert s.sources[0]["path"] == "y.log" and s.sources[0]["client"] == "Acme"
    assert s.sources[2]["password"] == SECRET
    assert s.handoff["servicenow"]["password"] == "sn-secret" and "teams" in s.handoff
    assert s.llm.provider == "ollama" and s.llm.model == "test-model" and s.llm.temperature == 0.3
    assert s.llm.api_key == ""
    integ.write_text("sources: [unclosed")
    s = load_settings(main)
    assert [e["name"] for e in s.sources] == ["a", "keep"] and s.llm.provider == "none"


@respx.mock
def test_config_references_are_shown_not_values(tmp_path, monkeypatch, settings):
    main = tmp_path / "main.yaml"
    main.write_text(yaml.safe_dump({
        "state_dir": str(tmp_path / "state2"), "integrations_file": str(tmp_path / "i.yaml"),
        "security": {"users_file": settings.security.users_file},
        "engine": {"labelled_templates": str(tmp_path / "none.csv")},
        "sources": [{"name": "splunk", "type": "splunk", "url": SPLUNK, "token": "${SPLUNK_TOKEN}"}]}))
    monkeypatch.setenv("SPLUNK_TOKEN", SECRET)
    app = create_app(load_settings(main), start_background=False)
    with TestClient(app) as client:
        admin = login(client, "admin")
        listed = {i["name"]: i for i in client.get("/integrations", headers=admin).json()}
        assert listed["splunk"]["config"]["token"] == "${SPLUNK_TOKEN}" and listed["splunk"]["origin"] == "config"
        info = respx.get(f"{SPLUNK}/services/server/info").mock(return_value=httpx.Response(
            200, json={"entry": [{"content": {"version": "9.3.1"}}]}))
        r = client.post("/integrations/test", headers=admin, json={
            "kind": "source", "type": "splunk", "name": "splunk", "config": {"url": SPLUNK, "token": "********"}})
        assert r.json()["ok"] and SECRET not in r.text
        assert info.calls.last.request.headers["Authorization"] == f"Bearer {SECRET}"  # the stored value was used
        r = client.delete("/integrations/splunk", headers=admin)
        assert r.status_code == 409
        # a UI entry may override a config entry; deleting it puts the config entry back
        r = client.post("/integrations", headers=admin, json={
            "kind": "source", "type": "splunk", "name": "splunk",
            "config": {"url": "https://other.example.com:8089", "token": "********"}})
        assert r.status_code == 200 and r.json()["integration"]["overrides_config"]
        assert r.json()["integration"]["config"]["token"] == "${SPLUNK_TOKEN}"  # the reference was kept
        e = client.app.state.engine
        assert e.sources["splunk"].http.base_url == "https://other.example.com:8089"
        r = client.delete("/integrations/splunk", headers=admin)
        assert r.status_code == 200 and r.json()["restored_from_config"]
        assert e.sources["splunk"].http.base_url == SPLUNK and e.sources["splunk"].config["token"] == SECRET


# -- AI model settings ----------------------------------------------------------------------


def test_llm_settings_view_save_and_key_handling(api, tmp_path):
    admin = login(api, "admin")
    assert api.get("/settings/llm", headers=login(api, "sre")).status_code == 403
    view = api.get("/settings/llm", headers=admin).json()
    assert view["current"]["provider"] == "none" and view["active"] == "none"
    assert {p["provider"] for p in view["providers"]} >= {"none", "anthropic", "ollama"}
    r = api.put("/settings/llm", headers=admin, json={"config": {"provider": "anthropic", "api_key": SECRET,
                                                                 "effort": "medium"}})
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    assert r.json()["secrets_to_persist"][0] == {"env": "ELA_LLM_API_KEY", "field": "api_key",
                                                 "powershell": 'setx ELA_LLM_API_KEY "<value you entered>"'}
    assert os.environ["ELA_LLM_API_KEY"] == SECRET
    text = file_text(tmp_path)
    assert SECRET not in text and yaml.safe_load(text)["llm"]["api_key"] == "${ELA_LLM_API_KEY}"
    e = engine_of(api)
    assert e.llm.cfg.provider == "anthropic" and e.llm.cfg.api_key == SECRET and e.settings.llm.effort == "medium"
    view = api.get("/settings/llm", headers=admin).json()
    assert view["current"]["api_key"] == "${ELA_LLM_API_KEY}" and view["current"]["api_key_set"]
    assert view["origin"] == "ui" and SECRET not in json.dumps(view)
    # a reference is stored as it is; the mask keeps the stored key
    r = api.put("/settings/llm", headers=admin, json={"config": {"api_key": "${ANTHROPIC_API_KEY}"}})
    assert yaml.safe_load(file_text(tmp_path))["llm"]["api_key"] == "${ANTHROPIC_API_KEY}"
    assert r.json()["secrets_to_persist"] == []
    r = api.put("/settings/llm", headers=admin, json={"config": {"api_key": "********", "max_tokens": 900}})
    assert yaml.safe_load(file_text(tmp_path))["llm"]["api_key"] == "${ANTHROPIC_API_KEY}"
    # evidence mode
    r = api.put("/settings/llm", headers=admin, json={"config": {"provider": "none"}})
    assert r.json()["active"] == "none" and e.llm.label == "none"
    assert api.put("/settings/llm", headers=admin, json={"config": {"provider": "skynet"}}).status_code == 400
    assert api.put("/settings/llm", headers=admin, json={"config": {"effort": "huge"}}).status_code == 400
    assert api.put("/settings/llm", headers=admin, json={"config": {"bogus": 1}}).status_code == 400
    audit = api.get("/audit", headers=admin).json()
    assert any(a["action"] == "llm_settings" for a in audit) and SECRET not in json.dumps(audit)


def test_llm_test_uses_the_given_config_without_saving(api, tmp_path, monkeypatch):
    admin = login(api, "admin")
    e = engine_of(api)
    seen = {}

    def fake_ping(cfg=None):
        seen["cfg"] = cfg
        return {"ok": False, "detail": f"rejected key {cfg.api_key}", "latency_ms": None, "model": cfg.model}

    monkeypatch.setattr(e.llm, "ping", fake_ping)
    r = api.post("/settings/llm/test", headers=admin, json={"config": {"provider": "ollama", "model": "test-model",
                                                                       "api_key": SECRET}})
    assert r.status_code == 200 and not r.json()["ok"] and SECRET not in r.text
    assert seen["cfg"].provider == "ollama" and seen["cfg"].api_key == SECRET
    assert e.llm.cfg.provider == "none" and not file_text(tmp_path)


def test_llm_fallback_chain_saved_shown_tested_and_merged(api, tmp_path, monkeypatch):
    admin = login(api, "admin")
    e = engine_of(api)
    other = "an0ther-gateway-key-5432"
    r = api.put("/settings/llm", headers=admin, json={
        "config": {"provider": "ollama", "model": "ollama/test-model", "name": "local"},
        "fallbacks": [
            {"name": "gateway", "provider": "openai_compatible", "model": "test-model",
             "api_base": "https://gateway.example.com", "api_key": other, "privilege": "minimal",
             "ca_bundle": "C:/certs/root.pem", "cooldown_seconds": 60},
            {"name": "claude", "provider": "anthropic", "api_key": "${ANTHROPIC_API_KEY}"},
        ]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert other not in r.text
    assert [s["env"] for s in out["secrets_to_persist"]] == ["ELA_LLM_FALLBACK_1_API_KEY"]
    assert os.environ["ELA_LLM_FALLBACK_1_API_KEY"] == other
    saved = yaml.safe_load(file_text(tmp_path))
    assert other not in file_text(tmp_path)
    assert [t["api_key"] for t in saved["llm_fallbacks"]] == ["${ELA_LLM_FALLBACK_1_API_KEY}", "${ANTHROPIC_API_KEY}"]
    assert saved["llm"]["provider"] == "ollama"
    # applied at once: the live chain has three tiers, the key expanded only in memory
    assert [t.name for t in e.settings.llm_fallbacks] == ["gateway", "claude"]
    assert e.llm.fallbacks[0].api_key == other and e.llm.fallbacks[0].privilege == "minimal"
    assert [c["name"] for c in out["chain"]] == ["local", "gateway", "claude"]
    view = api.get("/settings/llm", headers=admin).json()
    assert [f["api_key"] for f in view["fallbacks"]] == ["${ELA_LLM_FALLBACK_1_API_KEY}", "${ANTHROPIC_API_KEY}"]
    assert [f["tier"] for f in view["fallbacks"]] == [1, 2] and view["fallbacks"][0]["api_key_set"]
    assert {"index", "name", "provider", "model", "privilege", "state", "retry_in_s", "last_error", "last_ok",
            "calls", "failures"} <= set(view["chain"][1]) and view["supports_fallbacks"]
    assert other not in json.dumps(view)
    # the masked key sent back keeps the stored reference; PUT without fallbacks keeps the chain
    tiers = view["fallbacks"]
    tiers[0]["cooldown_seconds"] = 30
    r = api.put("/settings/llm", headers=admin, json={"config": {}, "fallbacks": tiers})
    assert r.status_code == 200, r.text
    assert r.json()["secrets_to_persist"] == []
    saved = yaml.safe_load(file_text(tmp_path))
    assert saved["llm_fallbacks"][0]["api_key"] == "${ELA_LLM_FALLBACK_1_API_KEY}"
    assert saved["llm_fallbacks"][0]["cooldown_seconds"] == 30
    api.put("/settings/llm", headers=admin, json={"config": {"max_tokens": 800}})
    assert len(e.llm.fallbacks) == 2 and len(yaml.safe_load(file_text(tmp_path))["llm_fallbacks"]) == 2
    # test one tier: its stored key is used, nothing changes, the key never comes back
    seen = {}

    def fake_ping(cfg=None):
        seen["cfg"] = cfg
        return {"ok": False, "detail": f"401 for key {cfg.api_key}", "latency_ms": None, "model": cfg.model}

    monkeypatch.setattr(e.llm, "ping", fake_ping)
    r = api.post("/settings/llm/test", headers=admin, json={"config": {"model": "test-model-2"}, "tier": 1})
    assert r.status_code == 200 and r.json()["tier"] == 1 and other not in r.text
    assert seen["cfg"].api_key == other and seen["cfg"].model == "test-model-2"
    assert e.llm.fallbacks[0].model == "test-model"
    assert api.post("/settings/llm/test", headers=admin, json={"config": {}, "tier": 5}).status_code == 400
    bad = {"config": {}, "fallbacks": [{"provider": "ollama", "model": "m", "privilege": "root"}]}
    assert api.put("/settings/llm", headers=admin, json=bad).status_code == 400
    # start-up merge: the file's tiers replace the config's as a whole, references expanded
    main = tmp_path / "main.yaml"
    main.write_text(yaml.safe_dump({
        "state_dir": str(tmp_path / "state3"), "integrations_file": str(tmp_path / "integrations.yaml"),
        "llm_fallbacks": [{"name": "from-config", "provider": "ollama", "model": "m1"},
                          {"name": "from-config-2", "provider": "ollama", "model": "m2"},
                          {"name": "from-config-3", "provider": "ollama", "model": "m3"}]}))
    settings = load_settings(main)
    assert [t.name for t in settings.llm_fallbacks] == ["gateway", "claude"]
    assert settings.llm_fallbacks[0].api_key == other and settings.llm.provider == "ollama"
    # an empty list clears the chain
    r = api.put("/settings/llm", headers=admin, json={"config": {}, "fallbacks": []})
    assert r.json()["fallbacks"] == [] and e.llm.fallbacks == []
    assert yaml.safe_load(file_text(tmp_path))["llm_fallbacks"] == []
    assert load_settings(main).llm_fallbacks == []
    audit = api.get("/audit", headers=admin).json()
    assert other not in json.dumps(audit)


def test_ollama_models_reports_unreachable_as_a_message(api, monkeypatch):
    admin = login(api, "admin")
    from urllib.error import URLError

    def down(base, timeout=5.0):
        raise URLError("connection refused")

    monkeypatch.setattr(llm_settings, "list_ollama_models", down)
    r = api.get("/settings/llm/ollama-models", headers=admin, params={"api_base": "http://localhost:11434"})
    assert r.status_code == 200 and r.json()["models"] == [] and "not reachable" in r.json()["error"]
    monkeypatch.setattr(llm_settings, "list_ollama_models", lambda base, timeout=5.0: ["ollama/test-model"])
    r = api.get("/settings/llm/ollama-models", headers=admin)
    assert r.json() == {"models": ["ollama/test-model"], "api_base": "http://localhost:11434"}
    r = api.get("/settings/llm/ollama-models", headers=admin, params={"api_base": "file:///etc/passwd"})
    assert r.json()["models"] == [] and "http" in r.json()["error"]
