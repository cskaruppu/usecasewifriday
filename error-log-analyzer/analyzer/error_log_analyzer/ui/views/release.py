import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import hhmm

st.title("Release guard")
st.caption("Deployments are detected from version changes in the logs (or read from the change system). "
           "For each one: the error rate before and after, and every error template first seen with the new version.")

window = max(st.session_state.get("window", 60), 180)
deps = client.safe(client.get, "/release-guard", window=window)
if deps is None:
    st.stop()
if not deps:
    st.info(f"No deployments in the last {window // 60} h.", icon=":material/info:")
    st.stop()

VERDICT = {"Regression suspected": ("error", ":material/warning:"), "Watch": ("warning", ":material/visibility:"),
           "No regression seen": ("success", ":material/check_circle:")}
for d in deps:
    kind, icon = VERDICT[d["verdict"]]
    with st.container(border=True):
        h1, h2 = st.columns([3, 2], vertical_alignment="center")
        h1.markdown(f"### {d['service']} {d['previous_version'] or '?'} → {d['version']}")
        h1.caption(f"{hhmm(d['time'])} UTC · {d['env'] or 'env unknown'} · "
                   f"{'detected from logs' if d['source'] == 'detected' else d['source']}"
                   f"{' · change ' + d['change_id'] if d.get('change_id') else ''}")
        getattr(h2, kind)(f"**{d['verdict']}**: {d['reason']}", icon=icon)
        m = st.columns(4)
        m[0].metric("Errors / min before", f"{d['rate_before']:.1f}", border=True, help="15 minutes before the deploy")
        delta = None if not d["rate_before"] else f"{(d['rate_after'] - d['rate_before']) / d['rate_before']:+.0%}"
        m[1].metric("Errors / min after", f"{d['rate_after']:.1f}", delta, delta_color="inverse", border=True,
                    help=f"First {d['after_minutes']:g} minutes after the deploy")
        m[2].metric("New error templates", len(d["new_templates"]), border=True)
        m[3].metric("Rollback runbook", d["rollback_runbook"]["id"] if d["rollback_runbook"] else "none", border=True,
                    help=d["rollback_runbook"]["title"] if d["rollback_runbook"] else "No rollback runbook in the KB")
        if not d["history"]:
            st.caption("No logs from before this deploy, so 'new since deploy' can't be judged.")
        if d["new_templates"]:
            df = pd.DataFrame([{"Template id": t["cluster_id"], "Level": t["level"], "Template (masked)": t["template"],
                                "Events": t["count"], "First seen": hhmm(t["first_seen"], True),
                                "Guide": {"high": "Guide ready", "medium": "Verify first",
                                          "low": "Escalated"}.get(t["band"], "Analyzing")}
                               for t in d["new_templates"]])
            ev = st.dataframe(df, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                              key=f"rg_{d['service']}_{d['version']}",
                              column_config={"Template (masked)": st.column_config.TextColumn(width=460)})
            if ev.selection.rows:
                st.session_state["cluster"] = df.iloc[ev.selection.rows[0]]["Template id"]
                st.switch_page("views/guide.py")
st.caption("A suggested rollback is advice only: the analyzer has no write access to any system.")
