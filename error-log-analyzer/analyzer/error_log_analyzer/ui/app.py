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
                for k in ("me", "persona", "cluster"):
                    st.session_state.pop(k, None)
                st.rerun()
        health = None
        try:
            health = client.get("/health")
        except client.ApiError as exc:
            notice("critical", "cloud_off", esc(exc.detail))
        if health and (health.get("demo") or health.get("clock") == "data"):
            st.html('<div class="demo-ids"><b>Demo sign-ins</b><br>'
                    '<code>viewer</code> · <code>engineer</code> · <code>sre</code> · <code>km</code> (knowledge manager) · '
                    '<code>admin</code><br>Personas: <code>l1</code> (L1, Client A only) · <code>sme</code> · '
                    '<code>manager</code><br>Password: the username followed by <code>-demo</code>, '
                    'e.g. <code>engineer-demo</code>.</div>')


# Every page path the signed-in app serves, plus "guide": the link that ServiceNow tickets and Teams cards carry
# ("Open in the analyzer" -> /guide?cluster=...). Before sign-in each path shows the sign-in form, so a deep link
# keeps its page and query string and opens straight after signing in instead of "Page not found".
PATHS = ["overview", "triage", "workspace", "queues", "release", "ask", "upload", "insights", "reports", "knowledge",
         "connections", "integrations", "governance", "guide"]

if "token" not in st.session_state:
    st.navigation([st.Page(login_page, title="Sign in", icon=":material/login:", default=True)]
                  + [st.Page(login_page, title="Sign in", url_path=p) for p in PATHS], position="hidden").run()
    st.stop()

user = st.session_state["user"]
meta = client.safe(client.get, "/meta", default=None)
if meta is None:
    if "token" not in st.session_state:
        st.rerun()
    st.stop()
st.session_state["meta"] = meta

# Who is signed in: persona (landing page and emphasis) and tenant scope. Older APIs have no /me fields for
# these; fall back to the role's default persona and all clients.
if "me" not in st.session_state:
    st.session_state["me"] = client.optional("/me", default={}) or {}
me = st.session_state["me"]
PERSONAS = me.get("personas") or {
    "l1": {"label": "L1 support", "landing": "triage", "focus": "Act on high-confidence incidents."},
    "l2l3": {"label": "L2/L3 engineer", "landing": "workspace", "focus": "Investigate one incident in depth."},
    "sme": {"label": "Subject-matter expert", "landing": "sme_queue", "focus": "Low-confidence incidents routed to you."},
    "manager": {"label": "Manager", "landing": "overview", "focus": "Heatmap, SLA risk and reports."},
}
DEFAULT_PERSONA = {"viewer": "l1", "engineer": "l2l3", "sre": "l2l3", "knowledge_manager": "sme", "admin": "manager"}
if st.session_state.get("persona") not in PERSONAS:
    st.session_state["persona"] = me.get("persona") or DEFAULT_PERSONA.get(user["role"], "l1")
persona = st.session_state["persona"]
st.session_state["tenants"] = me.get("tenants") or ["*"]


LANDING = {"triage": "triage", "workspace": "workspace", "sme_queue": "queues", "overview": "overview"}
# key -> (file, title, icon, permission)
SPEC = {
    "overview": ("overview.py", "Operations overview", "dashboard", "view"),
    "triage": ("triage.py", "Live triage", "monitoring", "view"),
    "workspace": ("guide.py", "Incident workspace", "fact_check", "view"),
    "queues": ("queues.py", "SME queue" if persona == "sme" else "Queues", "move_to_inbox", "view"),
    "release": ("release.py", "Release guard", "rocket_launch", "release_guard"),
    "ask": ("ask.py", "Ask the logs", "forum", "ask"),
    "upload": ("upload.py", "Upload and analyze", "upload_file", "analyze"),
    "insights": ("insights.py", "Insights", "insights", "view"),
    "reports": ("reports.py", "Reports", "summarize", "reports"),
    "knowledge": ("knowledge.py", "Knowledge hub", "menu_book", "view"),
    "connections": ("sources.py", "Connections", "hub", "view"),
    "governance": ("governance.py", "Governance", "admin_panel_settings", "admin"),
    "integrations": ("integrations.py", "Integrations", "cable", "admin"),
}
allowed = [k for k, v in SPEC.items() if client.can(v[3])]
landing = LANDING.get(PERSONAS[persona].get("landing"), "triage")
if landing not in allowed:
    landing = "triage"
PAGES = {k: st.Page(str(HERE / "views" / SPEC[k][0]), title=SPEC[k][1], icon=f":material/{SPEC[k][2]}:", url_path=k,
                    default=k == landing) for k in allowed}
# The persona's landing page is the default and comes first in its group: managers see the overview first,
# SMEs their queue, L2/L3 the incident workspace. Permissions still come from the role.
operate = ["overview", "triage", "workspace", "queues", "release", "ask"]
if landing in operate:
    operate.remove(landing)
    operate.insert(0, landing)
ORDER = {"Operate": operate, "Analyze": ["upload", "insights", "reports"],
         "Govern": ["knowledge", "connections", "integrations", "governance"]}
GROUPS = {g: [PAGES[k] for k in keys if k in PAGES] for g, keys in ORDER.items()}
GROUPS = {g: ps for g, ps in GROUPS.items() if ps}


def _guide_alias() -> None:  # /guide?cluster=... (hand-off links, older bookmarks) -> the incident workspace
    st.switch_page(PAGES["workspace"], query_params=st.query_params.to_dict())


pg = st.navigation([p for ps in GROUPS.values() for p in ps]
                   + [st.Page(_guide_alias, title="Incident workspace", url_path="guide")], position="hidden")
st.session_state["_group"] = next((g for g, ps in GROUPS.items() if any(p.title == pg.title for p in ps)), "")
st.session_state["_landing"] = landing
if st.session_state.pop("_persona_switched", False):
    st.switch_page(PAGES[landing])  # a new persona lands on its own page


def _persona_switched() -> None:
    # The choice lives in "persona" (not the widget key): widget state is dropped on the run that switches page.
    st.session_state["persona"] = st.session_state["_persona_w"]
    st.session_state["_persona_switched"] = True
    st.session_state.pop("cluster", None)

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
    st.html('<div class="sbrule"></div><div class="navgroup">Working as</div>')
    st.session_state["_persona_w"] = persona
    st.selectbox("Persona", list(PERSONAS), key="_persona_w", format_func=lambda k: PERSONAS[k]["label"],
                 label_visibility="collapsed", on_change=_persona_switched,
                 help="Changes your landing page and what is shown first. Permissions still follow your role.")
    st.html(f'<div class="sbfocus">{esc(PERSONAS[persona].get("focus") or "")}</div>')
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
context_bar(meta, user, scope, st.session_state.get("window", 60), tenants=st.session_state["tenants"])
pg.run()
