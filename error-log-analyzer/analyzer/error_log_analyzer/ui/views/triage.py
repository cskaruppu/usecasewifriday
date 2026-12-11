import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    GUIDE_STATUS,
    PLATFORM_LABEL,
    band_chip,
    empty_state,
    error_rate_chart,
    esc,
    hhmm,
    icon,
    kpis,
    notice,
    novelty_tag,
    num,
    page_header,
    queue_chip,
    service_colors,
    sev_chip,
    sparkline,
    svc_label,
    table,
)

meta = st.session_state["meta"]
svc = None if st.session_state.get("service", "All applications") == "All applications" else st.session_state["service"]
window = st.session_state.get("window", 60)
colors = service_colors(meta["services"])
win_txt = f"{window // 60} h" if window >= 60 and window % 60 == 0 else f"{window} min"

head_l, head_r = st.columns([4, 1], vertical_alignment="bottom")
with head_l:
    srcs = ", ".join(f"{PLATFORM_LABEL.get(s['type'], s['type'])} ({s['name']})" for s in meta["sources"])
    page_header("Live triage", f"Error templates across {esc(svc or 'all applications')} in the last {win_txt}, ranked by "
                               f"severity, frequency, novelty and business criticality. Read from {esc(srcs)}.")
live = head_r.toggle("Auto-refresh", value=meta["clock"] != "data", help="Refresh every 5 seconds")


@st.fragment(run_every="5s" if live else None)
def board() -> None:
    ov = client.safe(client.get, "/overview", service=svc, window=window)
    if ov is None:
        return
    tl = client.safe(client.get, "/timeline", service=svc, window=window) or {"points": [], "deployments": []}
    rows = [r for r in client.safe(client.get, "/clusters", service=svc, window=window) or [] if client.in_tenant(r)]

    for d in (ov.get("deployments") or [])[-2:]:
        new = [r for r in rows if r.get("new_since_deploy") and r["service"] == d["service"]]
        how = "detected from the logs" if d.get("source") == "detected" else f"from {d.get('source')}"
        body = (f'<b>{esc(d["service"])}</b> <span class="vers">{esc(d.get("previous_version") or "?")} → '
                f'<b>{esc(d["version"])}</b></span> deployed at <b class="tnum">{esc(hhmm(d["time"]))} UTC</b>'
                f'{" in " + esc(d["env"]) if d.get("env") else ""} · <span class="muted">{esc(how)}</span>')
        if new:
            meta_txt = (f'<span class="chip tone-serious">{icon("new_releases")}<span>{len(new)} new error '
                        f'template{"s" if len(new) != 1 else ""} since the deploy</span></span>')
        else:
            meta_txt = f'<span class="chip tone-good">{icon("check_circle")}<span>No new templates so far</span></span>'
        notice("deploy", "rocket_launch", body, meta_txt)
    if ov.get("injections"):
        notice("critical", "gpp_maybe", f'<b>{ov["injections"]} error template(s) contain text that looks like '
               'instructions to an AI tool</b> (prompt injection). It is shown as data and never followed.',
               '<span class="muted">Marked ⚠ in the table</span>')

    prev = ov.get("errors_prev") or 0
    errors = ov.get("errors") or 0
    if prev >= 20:
        change = (errors - prev) / prev
        arrow = "up" if change > 0 else "down"
        ctx = f'<span class="{arrow}">{icon("north" if change > 0 else "south")}{abs(change):.0%}</span> vs previous {win_txt}'
    else:
        ctx = (f'<span class="up">{icon("north")}from {num(prev)}</span> in the previous {win_txt}' if errors > prev
               else f"{num(prev)} in the previous {win_txt}")
    active = ov.get("active_clusters") or 0
    never = sum(1 for r in rows if r.get("novelty") == "new")
    kpis([
        {"label": "Error events", "icon": "error", "value": num(errors), "context": ctx,
         "help": "ERROR and FATAL events in the window, compared with the window before"},
        {"label": "Active templates", "icon": "category", "value": num(active),
         "context": "distinct WARN+ templates", "help": "Distinct WARN+ error templates in the window"},
        {"label": "New since deploy", "icon": "new_releases", "value": num(ov.get("new_since_deploy")),
         "context": (f'{num(never)} never seen before' if never else "first seen after a deploy"),
         "attn": bool(ov.get("new_since_deploy") or never),
         "help": "First seen after a deploy; 'never seen before' also has no known-error match"},
        {"label": "Guides ready", "icon": "verified", "value": num(ov.get("high_confidence")),
         "unit": f"/ {active}" if active else None, "context": "high confidence"},
        {"label": "Escalations", "icon": "outgoing_mail", "value": num(ov.get("escalations")),
         "context": "sent to owner teams",
         "help": "Guides with low confidence go to the owner team with a handoff note"},
    ])

    chart = error_rate_chart(tl, colors)
    with st.container(key="card_rate"):
        st.html(f'<div class="card-h" style="margin-bottom:0"><span class="t">{icon("show_chart")}Error rate</span>'
                f'<span class="s">ERROR+ events per minute by application, last {win_txt}, complete minutes (UTC). '
                f'Hover for values; dashed line marks a deployment.</span></div>')
        if chart is None:
            empty_state("monitoring", "No errors in this window", "The chart fills in as soon as ERROR events arrive.")
        else:
            st.altair_chart(chart, width="stretch")

    st.html(f'<div class="card-h" style="margin:18px 0 6px 0"><span class="t" style="font-size:15.5px">'
            f'{icon("table_rows")}Error templates</span><span class="s">Select a row to open its resolution guide.</span></div>')
    if not rows:
        empty_state("inbox", "No WARN or ERROR templates in this window", "Widen the window in the sidebar, or wait for "
                    "new events. Uploaded files appear here too.")
        return
    clients = sorted({r["client"] for r in rows if r.get("client")})
    f1, f2, f3, f4 = st.columns([1.7, 2.2, 1.6, 1.7], vertical_alignment="bottom")
    sev = f1.segmented_control("Severity", ["P1", "P2", "P3", "P4"], selection_mode="multi",
                               default=["P1", "P2", "P3", "P4"], key="sev_filter")
    cats = f2.multiselect("Category", meta["categories"], placeholder="All categories", key="cat_filter")
    pick = f3.multiselect("Client", clients, placeholder="All clients", key="client_filter") if len(clients) > 1 else []
    only_new = f4.toggle("Only new", key="new_filter",
                         help="Never seen before (no known-error match) or first seen after a deploy")
    view = [r for r in rows if (r.get("severity") or "P4") in (sev or [])]
    if cats:
        view = [r for r in view if r.get("category") in cats]
    if pick:
        view = [r for r in view if r.get("client") in pick]
    if only_new:
        view = [r for r in view if r.get("new_since_deploy") or r.get("novelty") == "new"]
    if not view:
        empty_state("filter_alt_off", "No templates match these filters", "Clear a filter to see more.")
        return
    cols = [("Severity", "nowrap"), ("Template", ""), ("Client", "nowrap"), ("Events", "num"), ("Trend", "nowrap"),
            ("First seen", "num"), ("Category", "wrap"), ("Confidence · route", "nowrap")]
    out = []
    for r in view:
        new = novelty_tag(r)
        inj = '<span class="warnmark" title="Contains prompt-injection text (treated as data)">⚠ </span>' if r.get("injection") else ""
        owner = f' · {esc(r["owner_team"])}' if r.get("owner_team") else ""
        band = GUIDE_STATUS.get(r.get("guide"), r.get("band"))
        out.append({
            "id": r["cluster_id"],
            "Severity": sev_chip(r.get("severity")),
            "Template": f'<div class="tpl">{inj}{esc(r["template"])}</div><div class="tpl-meta">'
                        f'<span class="mono">{esc(r["cluster_id"])}</span>{svc_label(r["service"], colors)}'
                        f'<span>{owner.lstrip(" ·")}</span></div>',
            "Events": num(r.get("window_count")),
            "Trend": sparkline(r.get("trend") or []),
            "First seen": f'{esc(hhmm(r.get("first_seen")))}{new}',
            "Category": esc(r.get("category") or "Unclassified"),
            "Client": esc(r.get("client") or "–"),
            "Confidence · route": ((band_chip(r.get("band"), r.get("confidence"), short=True)
                                    if r.get("confidence") is not None else band_chip(band))
                                   + (f'<div style="margin-top:5px">{queue_chip(r["queue"])}</div>'
                                      if r.get("queue") else "")),
        })
    clicked = table(cols, out, key="triage_table", row_id="id",
                    caption=f"{len(view)} of {len(rows)} templates · ranked by severity × frequency × novelty × application "
                            "criticality · NEW = never seen before and no known-error match · route follows confidence "
                            "(high → act now, medium → L2/L3 review, low → SME) · template text is masked.")
    if clicked:
        st.session_state["cluster"] = clicked
        st.switch_page("views/guide.py")


board()
