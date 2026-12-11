"""Web UI for the TCS AI-Driven Application Error Log Analyzer.

Run with ``python -m error_log_analyzer ui`` (the API must be running) or ``python -m error_log_analyzer demo``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # allow `streamlit run error_log_analyzer/ui/app.py` from anywhere
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from error_log_analyzer import PRODUCT_NAME  # noqa: E402
from error_log_analyzer.ui import client  # noqa: E402
from error_log_analyzer.ui.components import (  # noqa: E402
    ROLE_LABEL,
    context_bar,
    esc,
    icon,
    initials,
    inject_css,
    notice,
)

HERE = Path(__file__).resolve().parent
st.set_page_config(page_title=PRODUCT_NAME, page_icon=str(HERE / "assets" / "icon.svg"), layout="wide",
                   initial_sidebar_state="expanded")
inject_css()

BRAND_ICON = "app/static/brand/icon.svg"


def login_page() -> None:
    st.html('<div style="height:3vh"></div>')
    _, left, right, _ = st.columns([0.18, 1.12, 0.92, 0.18], gap="large", vertical_alignment="center")
    with left, st.container(key="loginbrand"):
        st.html(
            f'<div class="lb-logo"><img src="{BRAND_ICON}" alt=""><div><div class="b1">TCS AI-Driven Application</div>'
            f'<div class="b2">Error Log Analyzer</div></div></div>'
            '<div class="lb-h">From error logs to a cited, confidence-scored resolution guide.</div>'
            '<div class="lb-p">One console over Splunk, Elasticsearch, Loki, ServiceNow and log files. Errors are '
            'grouped into templates, linked across services and explained with the evidence that supports each claim.</div>'
            '<div class="lb-list">'
            f'<div class="lb-item">{icon("visibility")}<div><b>Read-only by design</b>No write access to any log platform '
            'or change system. Steps are advice for your normal change process.</div></div>'
            f'<div class="lb-item">{icon("format_quote")}<div><b>Every claim is cited</b>Log lines, KB articles, past '
            'incidents and deployments, with a confidence score you can inspect.</div></div>'
            f'<div class="lb-item">{icon("policy")}<div><b>Masked and audited</b>Personal data is masked before storage '
            'or any model call. Every query is written to the audit log.</div></div></div>'
            '<div class="lb-foot">Role-based access · viewer, engineer, SRE, knowledge manager, administrator</div>')
    with right, st.container(key="loginform"):
        st.html('<div class="lf-h">Sign in</div><div class="lf-s">Use your console account. Sessions are '
                'read-only and audited.</div>')
        with st.form("login", border=False):
            user = st.text_input("Username", placeholder="e.g. engineer")
            pw = st.text_input("Password", type="password")
            go = st.form_submit_button("Sign in", type="primary", width="stretch", icon=":material/login:")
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
            notice("critical", "cloud_off", esc(exc.detail))
        if health and (health.get("demo") or health.get("clock") == "data"):
            st.html('<div class="demo-ids"><b>Demo sign-ins</b><br>'
                    '<code>viewer</code> · <code>engineer</code> · <code>sre</code> · <code>km</code> (knowledge manager) · '
                    '<code>admin</code><br>Password: the username followed by <code>-demo</code>, '
                    'e.g. <code>engineer-demo</code>.</div>')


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


def page(path: str, title: str, icon_: str, perm: str, **kw):
    return st.Page(str(HERE / "views" / path), title=title, icon=icon_, **kw) if client.can(perm) else None


GROUPS = {
    "Operate": [
        page("triage.py", "Live triage", ":material/monitoring:", "view", default=True, url_path="triage"),
        page("guide.py", "Resolution guide", ":material/fact_check:", "view", url_path="guide"),
        page("release.py", "Release guard", ":material/rocket_launch:", "release_guard", url_path="release"),
        page("ask.py", "Ask the logs", ":material/forum:", "ask", url_path="ask"),
    ],
    "Analyze": [
        page("upload.py", "Upload and analyze", ":material/upload_file:", "analyze", url_path="upload"),
        page("insights.py", "Insights", ":material/insights:", "view", url_path="insights"),
    ],
    "Govern": [
        page("knowledge.py", "Knowledge", ":material/menu_book:", "view", url_path="knowledge"),
        page("sources.py", "Connections", ":material/hub:", "view", url_path="connections"),
    ],
}
GROUPS = {g: [p for p in ps if p] for g, ps in GROUPS.items()}
GROUPS = {g: ps for g, ps in GROUPS.items() if ps}
pg = st.navigation([p for ps in GROUPS.values() for p in ps], position="hidden")
st.session_state["_group"] = next((g for g, ps in GROUPS.items() if any(p.title == pg.title for p in ps)), "")

with st.sidebar:
    st.html(f'<div class="brand"><img src="{BRAND_ICON}" alt=""><div><div class="b1">TCS AI-Driven Application</div>'
            f'<div class="b2">Error Log Analyzer</div></div></div>')
    for group, pages in GROUPS.items():
        st.html(f'<div class="navgroup">{esc(group)}</div>')
        for p in pages:
            if p.title == pg.title:
                with st.container(key="navactive"):
                    st.page_link(p)
            else:
                st.page_link(p)
    st.html('<div class="sbrule"></div><div class="navgroup">Scope</div>')
    services = ["All applications"] + meta["services"]
    st.selectbox("Application", services, key="service")
    st.selectbox("Window", [15, 60, 180, 720, 1440], index=1, key="window",
                 format_func=lambda m: f"Last {m // 60} h" if m >= 60 else f"Last {m} min")
    if meta["demo"] and client.can("demo_control"):
        with st.expander("Demo scenarios", icon=":material/play_circle:"):
            scenarios = client.safe(client.get, "/demo/scenarios", default=[]) or []
            if isinstance(scenarios, dict):
                scenarios = scenarios.get("scenarios", [])
            if scenarios:
                # The generator identifies a scenario by "id" and names it in "name" (older builds: "name"/"title").
                names = {(s.get("id") or s.get("name")) if isinstance(s, dict) else s: s for s in scenarios}

                def _title(n: str) -> str:
                    info = names[n]
                    if not isinstance(info, dict):
                        return n
                    return info.get("title") or (info.get("name") if info.get("id") else None) or n

                choice = st.selectbox("Scenario", list(names), label_visibility="collapsed", format_func=_title)
                info = names[choice]
                if isinstance(info, dict) and info.get("description"):
                    st.caption(info["description"])
                if st.button("Inject now", icon=":material/bolt:", width="stretch"):
                    out = client.safe(client.post, "/demo/inject", {"scenario": choice})
                    if out is not None:
                        st.toast(f"Injected: {_title(choice)}. Errors appear within a few seconds.", icon=":material/bolt:")
            else:
                st.caption("Generator not reachable.")
    role = ROLE_LABEL.get(user["role"], user["role"].replace("_", " ").title())
    st.html(f'<div class="sbrule"></div><div class="sbuser"><span class="av">{esc(initials(user["name"]))}</span>'
            f'<div><div class="n">{esc(user["name"])}</div><div class="r">{esc(role)} · read-only</div></div></div>'
            f'<div class="sbnote">{icon("policy")}Every query is audited</div>')
    with st.container(key="signout"):
        if st.button("Sign out", icon=":material/logout:", type="tertiary"):
            for k in ("token", "user", "meta"):
                st.session_state.pop(k, None)
            st.rerun()

scope = st.session_state.get("service", "All applications")
context_bar(meta, user, scope, st.session_state.get("window", 60))
pg.run()
