import json
from datetime import datetime, timezone

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    ROLE_LABEL,
    chip,
    empty_state,
    esc,
    icon,
    notice,
    num,
    page_header,
    platform_badge,
    table,
)

page_header("Connections", "Read-only connections to log platforms and knowledge systems. Add a platform with a few lines "
                           "of YAML (see config/examples/connectors.example.yaml); secrets come from environment variables.")

srcs = client.safe(client.get, "/sources") or []
logs = [s for s in srcs if "(knowledge)" not in str(s.get("type"))]
know = [s for s in srcs if "(knowledge)" in str(s.get("type"))]


def _when(value: str | None) -> str:
    if not value:
        return "–"
    return str(value)[:19].replace("T", " ") + " UTC"


def _clock(value: str | None) -> str:
    """Time of day only; the full timestamp is in the tooltip."""
    text = str(value or "")
    return text[11:19] if len(text) >= 19 else (text or "–")


st.html(f'<div class="card-h" style="margin:6px 0 8px 0"><span class="t" style="font-size:15.5px">{icon("dns")}Log sources'
        f'</span><span class="s">{len(logs)} configured · polled on a schedule, never written to</span></div>')
if not logs:
    empty_state("power_off", "No log sources configured", "Add one under sources: in the configuration file.")
for s in logs:
    poll = s.get("poll") or {}
    warning = s.get("last_warning") or poll.get("last_warning")
    if s.get("last_error"):
        status = chip("Error", "critical", "error")
    elif not s.get("enabled", True):
        status = chip("Disabled", "neutral", "pause_circle")
    elif warning:
        status = chip("Connected · warning", "warning", "warning")
    elif s.get("last_poll"):
        status = chip("Connected", "good", "check_circle")
    else:
        status = chip("Waiting for first poll", "neutral", "hourglass_empty")
    with st.container(key=f"card_src_{s['name']}"):
        c1, c2 = st.columns([4, 1], vertical_alignment="center")
        with c1:
            st.html(
                f'<div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">'
                f'<div style="min-width:220px"><div style="font-weight:650;font-size:15px;display:flex;gap:8px;align-items:center">'
                f'{esc(s["name"])} {platform_badge(s.get("type"))}</div>'
                f'<div style="margin-top:6px">{status}</div></div>'
                f'<div class="figs" style="flex:1;grid-template-columns:repeat(4,minmax(0,1fr));min-width:460px">'
                f'<div><div class="fv">{num(s.get("events_read") or poll.get("events"))}</div><div class="fl">Events read</div></div>'
                f'<div><div class="fv">{num(poll.get("polls"))}</div><div class="fl">Polls</div></div>'
                f'<div><div class="fv">{num(poll.get("errors"))}</div><div class="fl">Poll errors</div></div>'
                f'<div title="{esc(_when(s.get("last_poll")))}"><div class="fv tnum">{esc(_clock(s.get("last_poll")))}</div>'
                f'<div class="fl">Last poll · UTC</div></div></div></div>')
        with c2:
            if client.can("admin") and st.button("Test connection", key=f"test_{s['name']}", icon=":material/network_check:",
                                                 width="stretch"):
                res = client.safe(client.post, f"/sources/{s['name']}/test")
                if res:
                    lat = f" · {res['latency_ms']:.0f} ms" if res.get("latency_ms") is not None else ""
                    (st.success if res.get("ok") else st.error)(f"{res.get('detail', '')}{lat}")
        if s.get("last_error"):
            notice("critical", "error", f"<b>Last error</b> · {esc(s['last_error'])}")
        if warning:
            notice("serious", "warning", f"<b>Warning</b> · {esc(warning)}")
        if client.can("admin") and s.get("config"):
            with st.expander("Configuration (secrets redacted)", icon=":material/settings:"):
                st.code(json.dumps(s["config"], indent=2), language="json")

st.html(f'<div class="card-h" style="margin:22px 0 8px 0"><span class="t" style="font-size:15.5px">{icon("menu_book")}'
        f'Knowledge providers</span><span class="s">where guides find KB articles, runbooks, incidents and the CMDB</span></div>')
if know:
    rows = [{"Name": f'<b>{esc(k["name"])}</b>',
             "Type": platform_badge(k["type"].replace(" (knowledge)", "")),
             "Serves": " ".join(f'<span class="pbadge">{esc(x)}</span>' for x in k.get("serves", [])),
             "Status": chip("Error", "critical", "error", title=k["last_error"]) if k.get("last_error")
             else chip("OK", "good", "check_circle")} for k in know]
    table([("Name", "nowrap"), ("Type", "nowrap"), ("Serves", ""), ("Status", "nowrap")], rows, key="know_table")
    if client.can("admin"):
        with st.container(horizontal=True):
            for k in know:
                if st.button(f"Test {k['name']}", key=f"testk_{k['name']}", type="tertiary", icon=":material/network_check:"):
                    res = client.safe(client.post, f"/sources/{k['name']}/test")
                    if res:
                        (st.success if res.get("ok") else st.error)(res.get("detail", ""))
else:
    empty_state("menu_book", "No knowledge providers configured")

if client.can("admin"):
    st.html(f'<div class="card-h" style="margin:22px 0 8px 0"><span class="t" style="font-size:15.5px">{icon("policy")}'
            f'Audit log</span><span class="s">every sign-in, data access and action, newest first</span></div>')
    audit = client.safe(client.get, "/audit", limit=200) or []
    if audit:
        verbs = {"login": "login", "login_failed": "block", "view_cluster": "visibility", "ask": "forum", "upload": "upload_file",
                 "reset": "restart_alt", "test_source": "network_check", "kb_reload": "sync", "demo_inject": "bolt",
                 "regenerate_guide": "refresh"}
        show_all = st.toggle(f"Show all {min(len(audit), 200)} loaded entries", key="audit_all") if len(audit) > 12 else True
        rows = []
        for a in audit[:200 if show_all else 12]:
            try:
                when = datetime.fromtimestamp(float(a["ts"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            except (TypeError, ValueError):
                when = str(a.get("ts"))
            act = str(a.get("action") or "")
            ic = verbs.get(act, "thumbs_up_down" if act.startswith("feedback") else "radio_button_unchecked")
            detail = a.get("detail") or ""
            try:
                dd = json.loads(detail) if detail else {}
                detail = " · ".join(f"{k}={v}" for k, v in dd.items() if v not in (None, "", [], {}))
            except (TypeError, ValueError):
                pass
            rows.append({"Time (UTC)": f'<span class="mono">{esc(when)}</span>',
                         "User": f'<b>{esc(a.get("user"))}</b> <span class="muted">{esc(ROLE_LABEL.get(a.get("role"), a.get("role") or ""))}</span>',
                         "Action": f'<span class="svc">{icon(ic)}{esc(act.replace("_", " "))}</span>',
                         "Detail": f'<span class="mono" style="color:var(--ink-2)">{esc(detail[:140])}</span>',
                         "Rows": num(a.get("result_size")) if a.get("result_size") is not None else '<span class="muted">–</span>'})
        table([("Time (UTC)", "nowrap"), ("User", "nowrap"), ("Action", "nowrap"), ("Detail", ""), ("Rows", "num")], rows,
              key="audit_table", caption=f"Showing the latest {len(rows)} of {len(audit)} entries loaded.")
    with st.expander("Danger zone · reset demo data", icon=":material/restart_alt:"):
        st.caption("Deletes all ingested events, templates, guides and feedback in this installation's state folder. "
                   "Source systems are never touched.")
        if st.button("Reset now", type="primary"):
            if client.safe(client.post, "/admin/reset"):
                st.toast("Reset done.")
