"""Web UI for the TCS AI-Driven Application Error Log Analyzer.

Run with ``python -m logsage ui`` (the API must be running) or ``python -m logsage demo``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # allow `streamlit run logsage/ui/app.py` from anywhere
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from logsage import PRODUCT_NAME  # noqa: E402
from logsage.ui import client  # noqa: E402
from logsage.ui.components import inject_css  # noqa: E402

HERE = Path(__file__).resolve().parent
st.set_page_config(page_title=PRODUCT_NAME, page_icon=str(HERE / "assets" / "icon.svg"), layout="wide")
inject_css()
st.logo(str(HERE / "assets" / "logo.svg"), size="large", icon_image=str(HERE / "assets" / "icon.svg"))


def login_page() -> None:
    _, mid, _ = st.columns([1, 1.3, 1])
    with mid:
        st.image(str(HERE / "assets" / "logo.svg"), width=300)
        st.markdown(f"### Sign in")
        st.caption("Read-only access to application error logs. Every query is audited.")
        with st.form("login"):
            user = st.text_input("Username", placeholder="e.g. engineer")
            pw = st.text_input("Password", type="password")
            go = st.form_submit_button("Sign in", type="primary", width="stretch")
        if go:
            try:
                out = client.post("/auth/login", {"username": user, "password": pw})
            except client.ApiError as exc:
                st.error(exc.detail, icon=":material/error:")
            else:
                st.session_state["token"] = out["token"]
                st.session_state["user"] = out["user"]
                st.rerun()
        health = None
        try:
            health = client.get("/health")
        except client.ApiError as exc:
            st.warning(exc.detail, icon=":material/cloud_off:")
        if health and health.get("demo") or (health and health.get("clock") == "data"):
            st.caption("Demo sign-ins: viewer, engineer, sre, km (knowledge manager), admin. "
                       "Password: the username followed by -demo, e.g. engineer-demo.")


if "token" not in st.session_state:
    st.navigation([st.Page(login_page, title="Sign in", icon=":material/login:")], position="hidden").run()
    st.stop()

user = st.session_state["user"]
meta = client.safe(client.get, "/meta", default=None)
if meta is None:
    if "token" not in st.session_state:
        st.rerun()
    st.stop()
st.session_state["meta"] = meta


def page(path: str, title: str, icon: str, perm: str, **kw):
    return st.Page(str(HERE / "views" / path), title=title, icon=icon, **kw) if client.can(perm) else None


sections = {
    "Operate": [
        page("triage.py", "Live triage", ":material/monitoring:", "view", default=True, url_path="triage"),
        page("guide.py", "Resolution guide", ":material/fact_check:", "view", url_path="guide"),
        page("release.py", "Release guard", ":material/rocket_launch:", "release_guard", url_path="release"),
        page("upload.py", "Upload and analyze", ":material/upload_file:", "analyze", url_path="upload"),
        page("ask.py", "Ask the logs", ":material/forum:", "ask", url_path="ask"),
    ],
    "Improve": [
        page("knowledge.py", "Knowledge", ":material/menu_book:", "view", url_path="knowledge"),
        page("insights.py", "Insights", ":material/insights:", "view", url_path="insights"),
    ],
    "Settings": [
        page("sources.py", "Connections", ":material/hub:", "view", url_path="connections"),
    ],
}
pg = st.navigation({k: [p for p in v if p] for k, v in sections.items() if any(v)})

with st.sidebar:
    services = ["All applications"] + meta["services"]
    st.selectbox("Application", services, key="service")
    st.selectbox("Window", [15, 60, 180, 720, 1440], index=1, key="window",
                 format_func=lambda m: f"Last {m // 60} h" if m >= 60 else f"Last {m} min")
    st.divider()
    st.markdown(f":material/account_circle: **{user['name']}**  \n{user['role'].replace('_', ' ').title()} · "
                f"read-only access")
    mode = "Evidence mode (offline)" if meta["llm"] == "none" else f"LLM: {meta['llm']}"
    st.badge(mode, icon=":material/psychology:", color="blue")
    if meta["clock"] == "data":
        st.badge("Sample data", icon=":material/science:", color="violet")
    elif meta["demo"]:
        st.badge("Live demo · synthetic data", icon=":material/science:", color="violet")
    if meta["demo"] and client.can("demo_control"):
        with st.expander("Demo scenarios", icon=":material/play_circle:"):
            scenarios = client.safe(client.get, "/demo/scenarios", default=[]) or []
            if isinstance(scenarios, dict):
                scenarios = scenarios.get("scenarios", [])
            if scenarios:
                names = {s["name"] if isinstance(s, dict) else s: s for s in scenarios}
                choice = st.selectbox("Scenario", list(names), label_visibility="collapsed",
                                      format_func=lambda n: names[n].get("title", n) if isinstance(names[n], dict) else n)
                info = names[choice]
                if isinstance(info, dict) and info.get("description"):
                    st.caption(info["description"])
                if st.button("Inject now", icon=":material/bolt:", width="stretch"):
                    out = client.safe(client.post, "/demo/inject", {"scenario": choice})
                    if out is not None:
                        st.toast(f"Injected {choice}. Errors appear within a few seconds.", icon=":material/bolt:")
            else:
                st.caption("Generator not reachable.")
    if st.button("Sign out", icon=":material/logout:", type="tertiary"):
        for k in ("token", "user", "meta"):
            st.session_state.pop(k, None)
        st.rerun()

pg.run()
