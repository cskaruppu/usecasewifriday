import pandas as pd
import streamlit as st

from logsage.ui import client
from logsage.ui.components import PLATFORM_LABEL, band, error_rate_chart, hhmm, service_colors

meta = st.session_state["meta"]
svc = None if st.session_state.get("service", "All applications") == "All applications" else st.session_state["service"]
window = st.session_state.get("window", 60)
colors = service_colors(meta["services"])

head_l, head_r = st.columns([3, 1], vertical_alignment="bottom")
head_l.title("Live triage")
live = head_r.toggle("Auto-refresh", value=meta["clock"] != "data", help="Refresh every 5 seconds")
st.caption(f"{svc or 'All applications'} · last {window} min · sources: "
           + ", ".join(f"{PLATFORM_LABEL.get(s['type'], s['type'])} ({s['name']})" for s in meta["sources"]))


@st.fragment(run_every="5s" if live else None)
def board() -> None:
    ov = client.safe(client.get, "/overview", service=svc, window=window)
    if ov is None:
        return
    tl = client.safe(client.get, "/timeline", service=svc, window=window) or {"points": [], "deployments": []}
    rows = client.safe(client.get, "/clusters", service=svc, window=window) or []

    for d in ov["deployments"][-2:]:
        new = [r for r in rows if r["new_since_deploy"] and r["service"] == d["service"]]
        msg = (f"**{d['service']} {d['version']}** deployed at {hhmm(d['time'])} UTC"
               f"{' (detected from the logs)' if d['source'] == 'detected' else ''}. ")
        if new:
            st.warning(msg + f"{len(new)} error template(s) first seen since the deploy, compared with "
                       f"{d['previous_version'] or 'the previous version'}. See Release guard.",
                       icon=":material/rocket_launch:")
        else:
            st.info(msg + "No new error templates since the deploy so far.", icon=":material/rocket_launch:")
    if ov["injections"]:
        st.error(f"{ov['injections']} error template(s) contain text that looks like instructions to an AI tool "
                 "(prompt injection). It is shown as data and never followed.", icon=":material/gpp_maybe:")

    prev = ov["errors_prev"]
    delta = None if not prev else f"{(ov['errors'] - prev) / prev:+.0%}"
    m = st.columns(5)
    m[0].metric(f"Error events ({window} min)", f"{ov['errors']:,}", delta, delta_color="inverse", border=True,
                help="ERROR and FATAL events, compared with the window before")
    m[1].metric("Active templates", ov["active_clusters"], border=True, help="Distinct WARN+ error templates")
    m[2].metric("New since deploy", ov["new_since_deploy"], border=True)
    m[3].metric("High-confidence guides", ov["high_confidence"], border=True)
    m[4].metric("Escalations", ov["escalations"], border=True, help="Guides with low confidence go to the owner team")

    with st.container(border=True):
        st.markdown(f"**Error rate** · ERROR+ events per minute by application, last {window} min")
        chart = error_rate_chart(tl, colors)
        if chart is None:
            st.caption("No errors in this window yet.")
        else:
            st.altair_chart(chart, width="stretch")

    st.subheader("Error templates", anchor=False)
    if not rows:
        st.caption("No WARN or ERROR templates in this window.")
        return
    f1, f2, f3 = st.columns([2, 3, 2], vertical_alignment="bottom")
    sev = f1.segmented_control("Severity", ["P1", "P2", "P3", "P4"], selection_mode="multi",
                               default=["P1", "P2", "P3", "P4"], key="sev_filter")
    cats = f2.multiselect("Category", meta["categories"], placeholder="All categories", key="cat_filter")
    only_new = f3.toggle("Only new since deploy", key="new_filter")
    df = pd.DataFrame([{
        "Severity": r["severity"] or "P4", "Template id": r["cluster_id"], "Application": r["service"],
        "Template (masked)": ("⚠ " if r["injection"] else "") + r["template"], "Events": r["window_count"],
        "Trend": r["trend"], "First seen": hhmm(r["first_seen"]) + (" · new" if r["new_since_deploy"] else ""),
        "Category": r["category"] or "", "Confidence": r["confidence"], "Guide": r["guide"],
        "Platforms": ", ".join(PLATFORM_LABEL.get(p, p) for p in r["platforms"]),
        "_new": bool(r["new_since_deploy"]),
    } for r in rows])
    view = df[df["Severity"].isin(sev or [])]
    if cats:
        view = view[view["Category"].isin(cats)]
    if only_new:
        view = view[view["_new"]]
    sev_tint = {"P1": "#fde2e2", "P2": "#fdebdf", "P3": "#fdf4d9"}
    guide_tint = {"Guide ready": "#e3f5e6", "Verify first": "#fdf4d9", "Escalated": "#fde2e2"}
    styled = (view.style.map(lambda v: f"background-color: {sev_tint.get(v, '')}", subset=["Severity"])
              .map(lambda v: f"background-color: {guide_tint.get(v, '')}", subset=["Guide"]))
    event = st.dataframe(
        styled, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key="triage_table",
        column_order=["Severity", "Template id", "Application", "Template (masked)", "Events", "Trend", "First seen",
                      "Category", "Confidence", "Guide", "Platforms"],
        column_config={
            "Severity": st.column_config.TextColumn(width=60),
            "Template id": st.column_config.TextColumn(width=78),
            "Application": st.column_config.TextColumn(width=110),
            "Template (masked)": st.column_config.TextColumn(width=330, help="Variable parts and PII replaced"),
            "Events": st.column_config.NumberColumn(format="localized", width=62),
            "Trend": st.column_config.LineChartColumn(y_min=0, width=86),
            "First seen": st.column_config.TextColumn(width=86),
            "Category": st.column_config.TextColumn(width=160),
            "Confidence": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f", width=92),
            "Guide": st.column_config.TextColumn(width=96),
            "Platforms": st.column_config.TextColumn(width=90),
        })
    st.caption("Ranked by severity × frequency × novelty × application criticality. Select a row to open its guide.")
    if event.selection.rows:
        st.session_state["cluster"] = view.iloc[event.selection.rows[0]]["Template id"]
        st.switch_page("views/guide.py")


board()
