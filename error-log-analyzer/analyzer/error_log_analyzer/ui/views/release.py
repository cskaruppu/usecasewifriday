import math

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    band_chip,
    chip,
    cite_chip,
    empty_state,
    esc,
    hhmm,
    icon,
    num,
    page_header,
    parse_ts,
    release_chart,
    service_colors,
    svc_label,
    table,
)

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
page_header("Release guard", "Each deployment is detected from version changes in the logs (or read from the change "
                             "system). For each one: the error rate before and after, and every error template first "
                             "seen with the new version.")

window = max(st.session_state.get("window", 60), 180)
deps = client.safe(client.get, "/release-guard", window=window)
if deps is None:
    st.stop()
if not deps:
    empty_state("rocket_launch", f"No deployments in the last {window // 60} h",
                "A deployment appears here as soon as a new version shows up in the logs or the change system.")
    st.stop()

VERDICT = {"Regression suspected": ("critical", "warning"), "Watch": ("serious", "visibility"),
           "No regression seen": ("good", "check_circle")}
now = parse_ts(meta.get("now"))

for i, d in enumerate(deps):
    tone, ic = VERDICT.get(d.get("verdict"), ("neutral", "help"))
    with st.container(key=f"card_rg_{i}"):
        how = "detected from the logs" if d.get("source") == "detected" else f"from {d.get('source')}"
        change = f' · change <span class="mono">{esc(d["change_id"])}</span>' if d.get("change_id") else ""
        st.html(
            f'<div style="display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap">'
            f'<div style="flex:1;min-width:320px"><div class="eyebrow" style="margin-bottom:4px">Deployment · '
            f'{esc(hhmm(d.get("time")))} UTC · {esc(d.get("env") or "env unknown")}</div>'
            f'<div style="font-size:18px;font-weight:650;display:flex;gap:10px;align-items:center">'
            f'{svc_label(d["service"], colors)}<span class="vers" style="font-size:15px">'
            f'{esc(d.get("previous_version") or "?")} → <b>{esc(d.get("version"))}</b></span></div>'
            f'<div class="muted" style="font-size:12.5px;margin-top:3px">{esc(how)}{change}</div></div>'
            f'<div style="text-align:right;max-width:520px">{chip(d.get("verdict") or "Unknown", tone, ic)}'
            f'<div style="font-size:13px;color:var(--ink-2);margin-top:6px">{esc((d.get("reason") or "").capitalize())}</div>'
            f'</div></div><div class="hr"></div>')
        left, right = st.columns([1.65, 1], gap="large", vertical_alignment="top")
        with left:
            dt = parse_ts(d.get("time"))
            span = 60
            if dt and now:
                span = max(60, int(math.ceil((now - dt).total_seconds() / 60)) + 25)
            tl = client.safe(client.get, "/timeline", service=d["service"], window=span) or {}
            chart = None
            if tl.get("points"):
                chart = release_chart(tl, d["service"], d["time"], d.get("version") or "", colors.get(d["service"], "#257de0"),
                                      d.get("rate_before"), d.get("rate_after"), d.get("after_minutes") or 15)
            if chart is not None:
                st.altair_chart(chart, width="stretch")
            else:
                st.caption("No per-minute data for this window.")
        with right:
            rb, ra = float(d.get("rate_before") or 0), float(d.get("rate_after") or 0)
            if rb == 0 and ra > 0:
                change_txt, ok = "new errors", False
            elif rb == 0:
                change_txt, ok = "no change", True
            else:
                ratio = ra / rb
                change_txt, ok = (f"×{ratio:.1f}" if ratio >= 1 else f"{(1 - ratio):.0%} lower"), ratio < 1.3
            after_min = d.get("after_minutes") or 15
            st.html(
                f'<div class="ba"><div class="side"><div class="l">Before · 15 min</div>'
                f'<div class="v">{rb:.1f}<small> /min</small></div><div class="d">{num(d.get("errors_before"))} errors</div></div>'
                f'<div class="mid">{icon("arrow_forward")}<span class="x{" ok" if ok else ""}">{esc(change_txt)}</span></div>'
                f'<div class="side" style="text-align:right"><div class="l">After · {after_min:g} min</div>'
                f'<div class="v">{ra:.1f}<small> /min</small></div><div class="d">{num(d.get("errors_after"))} errors</div></div></div>'
                f'<div class="kv" style="grid-template-columns:150px minmax(0,1fr)">'
                f'<div class="k">New error templates</div><div class="v"><b>{len(d.get("new_templates") or [])}</b>'
                f'{" first seen with " + esc(d.get("version")) if d.get("new_templates") else ""}</div>'
                f'<div class="k">Rollback runbook</div><div class="v">'
                + (f'{cite_chip(d["rollback_runbook"]["id"])} {esc(d["rollback_runbook"].get("title"))}' if d.get("rollback_runbook")
                   else '<span class="muted">None in the knowledge base</span>') + '</div>'
                f'<div class="k">Compared</div><div class="v ink2">15 min before the deploy with the first '
                f'{after_min:g} min after it, ERROR and FATAL events of {esc(d["service"])}</div></div>')
        if not d.get("history"):
            st.caption("No logs from before this deploy, so 'new since deploy' can't be judged.")
        new = d.get("new_templates") or []
        if new:
            rows = [{
                "id": t["cluster_id"],
                "Template": f'<div class="tpl">{esc(t["template"])}</div><div class="tpl-meta"><span class="mono">'
                            f'{esc(t["cluster_id"])}</span></div>',
                "Level": f'<span class="lvl lvl-{esc(t.get("level"))}">{esc(t.get("level"))}</span>',
                "Events": num(t.get("count")),
                "First seen": f'<span class="tnum">{esc(hhmm(t.get("first_seen"), True))}</span>',
                "Confidence": band_chip(t.get("band"), t.get("confidence"), short=True) if t.get("band") else band_chip(None),
            } for t in new]
            st.html('<div class="eyebrow" style="margin:6px 0 6px 0">Error templates first seen with this version</div>')
            clicked = table([("Template", ""), ("Level", "nowrap"), ("Events", "num"), ("First seen", "num"),
                             ("Confidence", "nowrap")], rows, key=f"rg_{d['service']}_{d.get('version')}", row_id="id")
            if clicked:
                st.session_state["cluster"] = clicked
                st.switch_page("views/guide.py")

st.caption("A suggested rollback is advice only: the analyzer has no write access to any system.")
