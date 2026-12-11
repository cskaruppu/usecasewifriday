import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import bar_chart

st.title("Insights")
st.caption("Computed from this installation's own activity. Nothing here is estimated or invented: empty means "
           "no data yet.")

ins = client.safe(client.get, "/insights")
if ins is None:
    st.stop()
fb, fn = ins["feedback"], ins["funnel"]

m = st.columns(5)
m[0].metric("Guides rated", fb["rated"], border=True)
m[1].metric("Acceptance rate", f"{fb['acceptance_rate']:.0%}" if fb["acceptance_rate"] is not None else "–",
            border=True, help="Accepted / (accepted + corrected + rejected)")
m[2].metric("Time to accepted guide", f"{ins['mttd_minutes']:.1f} min" if ins["mttd_minutes"] else "–",
            border=True, help="From the template's first event to an engineer accepting its guide (live mode only)")
m[3].metric("Average confidence", f"{ins['avg_confidence']:.2f}" if ins["avg_confidence"] else "–", border=True)
m[4].metric("Learned corrections", ins["learned_labels"], border=True,
            help="Category corrections the classifier learned without retraining")

c1, c2 = st.columns(2, gap="large")
with c1:
    with st.container(border=True):
        st.markdown("**Cost funnel** · how much reaches each stage")
        stages = pd.DataFrame({"Stage": ["Raw events read", "WARN+ events analyzed", "Error templates", "Guides written",
                                         "Guides that used an LLM", "LLM calls"],
                               "Count": [fn["raw_events"], fn["analyzed_events"], fn["templates"], fn["guides"],
                                         fn["guides_llm"], fn["llm_calls"]]})
        st.altair_chart(bar_chart(stages, "Count", "Stage", "Count"), width="stretch")
        st.caption(f"Tokens used: {fn['tokens']:,} · guide cache hits: {fn['cache_hits']:,} · LLM: {ins['llm']}. "
                   "Clustering means the model sees one template, not every line.")
with c2:
    with st.container(border=True):
        st.markdown("**Errors by category** · events in all templates")
        cats = pd.DataFrame(ins["by_category"])
        if not cats.empty:
            cats["category"] = cats["category"].fillna("Unclassified")
            st.altair_chart(bar_chart(cats, "events", "category", "Events"), width="stretch")
        else:
            st.caption("No data yet.")

c3, c4 = st.columns(2, gap="large")
with c3:
    with st.container(border=True):
        st.markdown("**Confidence calibration** · do high-confidence guides get accepted more?")
        if ins["calibration"]:
            cal = pd.DataFrame(ins["calibration"]).rename(columns={"band": "Band", "rated": "Rated",
                                                                   "accepted": "Accepted"})
            st.dataframe(cal, hide_index=True, width="stretch",
                         column_config={"Accepted": st.column_config.ProgressColumn(min_value=0, max_value=1,
                                                                                    format="percent")})
        else:
            st.caption("Rate a few guides (Accept / Correct / Reject) to see calibration.")
        bands = ins["bands"]
        st.caption("Guides by band: " + (", ".join(f"{k} {v}" for k, v in bands.items()) if bands else "none yet"))
with c4:
    with st.container(border=True):
        st.markdown("**Privacy** · values masked before storage or any model call")
        if ins["masked"]:
            masked = pd.DataFrame([{"Type": k.replace("_", " ").title(), "Masked": v} for k, v in ins["masked"].items()])
            st.altair_chart(bar_chart(masked, "Masked", "Type", "Values masked"), width="stretch")
        else:
            st.caption("Nothing masked yet.")

with st.container(border=True):
    st.markdown("**Most frequent templates**")
    top = pd.DataFrame(ins["top_templates"])
    if not top.empty:
        st.dataframe(top.rename(columns={"cluster_id": "Template id", "service": "Application",
                                         "template": "Template (masked)", "count": "Events", "category": "Category"}),
                     hide_index=True, width="stretch")
