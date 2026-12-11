import pytest
from fastapi.testclient import TestClient

from error_log_analyzer.api.main import create_app
from error_log_analyzer.mcp_server import build_server

from tests.conftest import demo_lines


@pytest.fixture
def api(settings):
    app = create_app(settings, start_background=False)
    with TestClient(app) as client:
        yield client


def login(client, user):
    r = client.post("/auth/login", json={"username": user, "password": f"{user}-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_requires_sign_in_and_rejects_bad_password(api):
    assert api.get("/clusters").status_code == 401
    assert api.post("/auth/login", json={"username": "engineer", "password": "nope"}).status_code == 401
    assert api.get("/clusters", headers={"Authorization": "Bearer forged"}).status_code == 401


def test_role_permissions(api):
    eng, viewer, km, admin = (login(api, u) for u in ("engineer", "viewer", "km", "admin"))
    up = api.post("/analyze/upload", json={"filename": "p.log", "text": "\n".join(demo_lines(40))}, headers=eng)
    assert up.status_code == 200 and up.json()["clusters"]
    cid = up.json()["clusters"][0]
    assert api.post("/analyze/upload", json={"text": "x"}, headers=viewer).status_code == 403
    assert api.post("/ask", json={"question": "top errors"}, headers=km).status_code == 403
    assert api.get("/audit", headers=eng).status_code == 403
    assert api.get("/kb/gaps", headers=km).status_code == 200
    # viewers see the guide but only a few lines of the template itself
    d = api.get(f"/clusters/{cid}", headers=viewer).json()
    assert d["guide"] and all(ln["own"] for ln in d["lines"]) and len(d["lines"]) <= 3
    audit = api.get("/audit", headers=admin).json()
    assert {"login", "upload", "view_cluster"} <= {a["action"] for a in audit}
    # live platform queries are refused for engineers, with a note
    out = api.post("/ask", json={"question": "how many errors", "live": True}, headers=eng).json()
    assert "SRE or admin" in out["note"]


def test_source_config_is_hidden_from_non_admins(api):
    eng = login(api, "engineer")
    assert all("config" not in s for s in api.get("/sources", headers=eng).json())


def test_mcp_server_lists_read_only_tools():
    import asyncio

    server = build_server(client=object())  # tools are only listed, not called
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {"list_error_clusters", "get_resolution_guide", "ask_logs", "release_guard", "submit_feedback"} <= names
    ro = {t.name for t in tools if t.annotations and t.annotations.read_only_hint}
    assert names - ro == {"submit_feedback"}
