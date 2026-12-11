import altair as alt
import pandas as pd
import streamlit as st

import mock_data as md
from components import BASELINE, GRID, INK_SECONDARY, SERIES, sample_data_note

st.title("Insights")
st.caption("Diagnosis time, recurring issues, guide acceptance and confidence calibration for the selected client.")
st.info("Illustrative sample values for the mockup. Replace them with results from the evaluation run.",
        icon=":material/science:")

m = st.columns(5)
m[0].metric("Mean time to diagnose", "11 min", "-27 min vs manual", delta_color="inverse", border=True)
m[1].metric("Guide acceptance", "76%", "+4 pts", border=True)
m[2].metric("High-band accepted", "88%", border=True, help="Share of guides scored 0.75 or above that engineers accepted")
m[3].metric("Macro-F1 (eval set)", "0.87", border=True, help="On the labelled synthetic set, eight categories")
m[4].metric("Tokens per cluster", "3.1k", "-0.4k", delta_color="inverse", border=True)

axis_x = dict(grid=False, domainColor=BASELINE, tickColor=BASELINE, labelColor=INK_SECONDARY, titleColor=INK_SECONDARY)
axis_y = dict(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY, titleColor=INK_SECONDARY)

left, right = st.columns(2, gap="medium")

with left, st.container(border=True):
    st.markdown("**Mean time to diagnose** · minutes, by week")
    d = md.mttd_trend()
    x = alt.X("week:N", sort=None, title=None, axis=alt.Axis(labelAngle=0, **axis_x))
    y = alt.Y("minutes:Q", title="Minutes", scale=alt.Scale(domain=[0, 45]), axis=alt.Axis(tickCount=4, **axis_y))
    base = alt.Chart(d).encode(x=x, y=y)
    line = base.mark_line(color=SERIES, strokeWidth=2)
    pts = base.mark_point(filled=True, size=70, color=SERIES, stroke="white", strokeWidth=2).encode(
        tooltip=[alt.Tooltip("week:N", title="Week"), alt.Tooltip("minutes:Q", title="Minutes")])
    end = base.transform_filter(alt.datum.week == d["week"].iloc[-1]).mark_text(
        align="left", dx=8, color="#191919", fontWeight="bold").encode(text=alt.value("LogSage · 11 min"))
    ref = pd.DataFrame({"y": [md.MANUAL_BASELINE_MIN]})
    rule = alt.Chart(ref).mark_rule(color=INK_SECONDARY, strokeDash=[4, 3]).encode(y="y:Q")
    rlabel = alt.Chart(ref).mark_text(align="left", baseline="top", x=4, dy=5, color=INK_SECONDARY).encode(
        y="y:Q", text=alt.value(f"Manual triage baseline · {md.MANUAL_BASELINE_MIN} min"))
    st.altair_chart((rule + rlabel + line + pts + end).properties(height=240, padding={"right": 110}),
                    width="stretch")

with right, st.container(border=True):
    st.markdown("**Confidence calibration** · share of guides accepted, by confidence score")
    c = md.calibration()
    x = alt.X("confidence:Q", title="Confidence score", scale=alt.Scale(domain=[0.3, 1]), axis=alt.Axis(tickCount=7, **axis_x))
    y = alt.Y("accepted:Q", title="Accepted", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format="%", tickCount=5, **axis_y))
    ideal = alt.Chart(pd.DataFrame({"confidence": [0.3, 1.0], "accepted": [0.3, 1.0]})).mark_line(
        color=BASELINE, strokeDash=[4, 3]).encode(x=x, y=y)
    ilabel = alt.Chart(pd.DataFrame({"confidence": [0.93], "accepted": [1.0]})).mark_text(
        align="right", dy=-6, color=INK_SECONDARY).encode(x=x, y=y, text=alt.value("Perfect calibration"))
    base = alt.Chart(c).encode(x=x, y=y)
    line = base.mark_line(color=SERIES, strokeWidth=2)
    pts = base.mark_point(filled=True, size=70, color=SERIES, stroke="white", strokeWidth=2).encode(
        tooltip=[alt.Tooltip("confidence:Q", title="Score bucket mid", format=".2f"),
                 alt.Tooltip("accepted:Q", title="Accepted", format=".0%"),
                 alt.Tooltip("guides:Q", title="Guides")])
    st.altair_chart((ideal + ilabel + line + pts).properties(height=240), width="stretch")

left2, right2 = st.columns(2, gap="medium")
with left2, st.container(border=True):
    st.markdown("**Top recurring templates** · events, last 30 days")
    t = md.top_templates()
    y = alt.Y("template:N", sort=None, title=None, axis=alt.Axis(labelLimit=260, domain=False, ticks=False, labelColor="#191919"))
    x = alt.X("events:Q", title=None, axis=None)
    bars = alt.Chart(t).mark_bar(color=SERIES, cornerRadiusEnd=4, height=14).encode(
        x=x, y=y, tooltip=[alt.Tooltip("template:N", title="Template"), alt.Tooltip("events:Q", title="Events", format=",")])
    vals = alt.Chart(t).mark_text(align="left", dx=6, color=INK_SECONDARY).encode(x=x, y=y, text=alt.Text("events:Q", format=","))
    st.altair_chart((bars + vals).properties(height=230, padding={"right": 50}), width="stretch")

with right2, st.container(border=True):
    st.markdown("**Recurring issues by application** · last 30 days")
    st.dataframe(pd.DataFrame({
        "Application": ["payments-api", "order-service", "auth-gateway"],
        "Clusters": [47, 31, 18],
        "Recurring": [12, 9, 6],
        "Escalations": [5, 3, 1],
        "Accepted": [0.78, 0.74, 0.71],
    }), hide_index=True, width="stretch", column_config={
        "Accepted": st.column_config.ProgressColumn(min_value=0, max_value=1, format="percent"),
        "Recurring": st.column_config.NumberColumn(help="Clusters seen in more than 3 of the last 4 weeks")})
    st.caption("Accepted guides become draft KB articles; see Knowledge.")

sample_data_note()
