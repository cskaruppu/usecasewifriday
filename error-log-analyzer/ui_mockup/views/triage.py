import altair as alt
import pandas as pd
import streamlit as st

import mock_data as md
from components import BASELINE, GRID, INK_SECONDARY, SERIES, sample_data_note

app, env = st.session_state.get("app", md.APPS[0]), st.session_state.get("env", md.ENVIRONMENTS[0])

head_l, head_r = st.columns([3, 1], vertical_alignment="bottom")
with head_l:
    st.title("Live triage board")
    st.caption(f"{app} · {env} · refreshes every 30 s · last refresh {md.NOW:%H:%M}:05")
with head_r:
    st.toggle("Auto-refresh", value=True)

st.warning(
    f"**Release {md.RELEASE} deployed at {md.DEPLOY_TIME:%H:%M}.** "
    "3 new error templates since the deploy, compared with the 2.3.0 baseline.",
    icon=":material/rocket_launch:",
)

df = md.clusters()
m = st.columns(5)
m[0].metric("Error events (1 h)", "18,420", "+312%", delta_color="inverse", border=True,
            help="Compared with the previous hour")
m[1].metric("Active clusters", "47", "+3", delta_color="inverse", border=True)
m[2].metric("New since deploy", "3", border=True)
m[3].metric("High-confidence guides", "31", border=True)
m[4].metric("Open escalations", "2", border=True)

# Error-rate chart with a deploy marker and a hover crosshair.
rate = md.error_rate()
x = alt.X("time:T", title=None, scale=alt.Scale(type="utc"),
          axis=alt.Axis(format="%H:%M", grid=False, domainColor=BASELINE, tickColor=BASELINE,
                        labelColor=INK_SECONDARY))
y = alt.Y("errors:Q", title="Errors / min",
          axis=alt.Axis(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY,
                        titleColor=INK_SECONDARY, tickCount=4))
base = alt.Chart(rate).encode(x=x, y=y)
area = base.mark_area(color=SERIES, opacity=0.12)
line = base.mark_line(color=SERIES, strokeWidth=2)
hover = alt.selection_point(nearest=True, on="pointerover", fields=["time"], empty=False)
hit = base.mark_rule(strokeWidth=12, opacity=0).add_params(hover).encode(
    tooltip=[alt.Tooltip("time:T", title="Minute", format="%H:%M", formatType="utc"),
             alt.Tooltip("errors:Q", title="Errors")])
cross = base.mark_rule(color=BASELINE).transform_filter(hover)
dot = base.mark_point(filled=True, size=70, color=SERIES, stroke="white", strokeWidth=2).transform_filter(hover)
deploy = pd.DataFrame({"time": [md.DEPLOY_TIME], "label": [f"Release {md.RELEASE} · {md.DEPLOY_TIME:%H:%M}"]})
rule = alt.Chart(deploy).mark_rule(color=INK_SECONDARY, strokeDash=[4, 3]).encode(x=x)
label = alt.Chart(deploy).mark_text(align="right", dx=-6, dy=4, baseline="top", color=INK_SECONDARY,
                                    fontSize=12).encode(x=x, y=alt.value(0), text="label:N")

with st.container(border=True):
    st.markdown("**Error rate** · errors per minute, last 60 minutes")
    st.altair_chart((area + line + rule + label + cross + dot + hit).properties(height=190),
                    width="stretch")

# Filters in one row above the table.
st.subheader("Clusters", anchor=False)
f1, f2, f3 = st.columns([2, 3, 2], vertical_alignment="bottom")
sev = f1.segmented_control("Severity", ["P1", "P2", "P3", "P4"], selection_mode="multi",
                           default=["P1", "P2", "P3", "P4"])
cats = f2.multiselect("Category", sorted(df["Category"].unique()), placeholder="All categories")
only_new = f3.toggle("Only new since deploy")

view = df[df["Severity"].isin(sev or [])]
if cats:
    view = view[view["Category"].isin(cats)]
if only_new:
    view = view[view["New since deploy"]]

SEV_TINT = {"P1": "#fde2e2", "P2": "#fdebdf", "P3": "#fdf4d9", "P4": ""}
GUIDE_TINT = {"Guide ready": "#e3f5e6", "Verify first": "#fdf4d9", "Escalated": "#fde2e2"}
styled = (view.style
          .map(lambda v: f"background-color: {SEV_TINT.get(v, '')}", subset=["Severity"])
          .map(lambda v: f"background-color: {GUIDE_TINT.get(v, '')}", subset=["Guide"]))

event = st.dataframe(
    styled,
    hide_index=True,
    width="stretch",
    on_select="rerun",
    selection_mode="single-row",
    column_order=["Severity", "Cluster", "Template (masked)", "Events", "Last 60 min", "First seen",
                  "Category", "Confidence", "Guide"],
    column_config={
        "Severity": st.column_config.TextColumn(width=64),
        "Cluster": st.column_config.TextColumn(width=78),
        "Template (masked)": st.column_config.TextColumn(width=330, help="PII and variable parts replaced by placeholders"),
        "Events": st.column_config.NumberColumn(format="localized", width=70),
        "Last 60 min": st.column_config.LineChartColumn(y_min=0, width=92),
        "First seen": st.column_config.TextColumn(width=96),
        "Category": st.column_config.TextColumn(width=178),
        "Confidence": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f", width=100),
        "Guide": st.column_config.TextColumn(width=100),
    },
)
st.caption("Select a row to open its resolution guide. Ranked by severity × frequency × novelty × app criticality.")
sample_data_note()

if event.selection.rows:
    st.session_state["cluster"] = view.iloc[event.selection.rows[0]]["Cluster"]
    st.switch_page("views/guide.py")
