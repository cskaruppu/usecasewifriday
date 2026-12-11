import json

import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import PLATFORM_LABEL

st.title("Connections")
st.caption("Read-only connections to log platforms and knowledge systems. Add a platform by adding a few lines of "
           "YAML (see config/examples/connectors.example.yaml); secrets come from environment variables.")

srcs = client.safe(client.get, "/sources") or []
logs = [s for s in srcs if "(knowledge)" not in str(s.get("type"))]
know = [s for s in srcs if "(knowledge)" in str(s.get("type"))]

st.subheader("Log sources", anchor=False)
for s in logs:
    with st.container(border=True):
        c1, c2, c3 = st.columns([3, 2, 1], vertical_alignment="center")
        status = ("Error", "red") if s.get("last_error") else (("Connected", "green") if s.get("last_poll")
                                                                else ("Waiting", "gray"))
        c1.markdown(f"**{s['name']}** · {PLATFORM_LABEL.get(s['type'], s['type'])}")
        c1.badge(status[0], color=status[1])
        poll = s.get("poll", {})
        c2.caption(f"Events read: {s.get('events_read', 0):,} · polls: {poll.get('polls', 0)} · "
                   f"errors: {poll.get('errors', 0)}  \nLast poll: {(s.get('last_poll') or '–')[:19].replace('T', ' ')}")
        if client.can("admin") and c3.button("Test", key=f"test_{s['name']}", icon=":material/network_check:"):
            res = client.safe(client.post, f"/sources/{s['name']}/test")
            if res:
                (st.success if res.get("ok") else st.error)(res.get("detail", ""))
        if s.get("last_error"):
            st.caption(f":red[{s['last_error']}]")
        if client.can("admin") and s.get("config"):
            with st.expander("Configuration (secrets redacted)"):
                st.code(json.dumps(s["config"], indent=2), language="json")

st.subheader("Knowledge providers", anchor=False)
if know:
    st.dataframe(pd.DataFrame([{"Name": k["name"], "Type": k["type"].replace(" (knowledge)", ""),
                                "Serves": ", ".join(k.get("serves", [])), "Status": k.get("last_error") or "OK"}
                               for k in know]), hide_index=True, width="stretch")
    if client.can("admin"):
        for k in know:
            if st.button(f"Test {k['name']}", key=f"testk_{k['name']}", type="tertiary"):
                res = client.safe(client.post, f"/sources/{k['name']}/test")
                if res:
                    (st.success if res.get("ok") else st.error)(res.get("detail", ""))

if client.can("admin"):
    st.subheader("Audit log", anchor=False)
    audit = client.safe(client.get, "/audit", limit=200) or []
    if audit:
        df = pd.DataFrame(audit)
        df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.strftime("%Y-%m-%d %H:%M:%S")
        st.dataframe(df[["ts", "user", "role", "action", "detail", "result_size"]], hide_index=True, width="stretch")
    with st.expander("Reset demo data", icon=":material/restart_alt:"):
        st.caption("Deletes all ingested events, templates, guides and feedback in this installation's state folder. "
                   "Source systems are never touched.")
        if st.button("Reset now", type="primary"):
            if client.safe(client.post, "/admin/reset"):
                st.toast("Reset done.")
