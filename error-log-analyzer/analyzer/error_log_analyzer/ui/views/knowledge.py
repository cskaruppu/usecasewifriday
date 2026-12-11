import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client

st.title("Knowledge")
st.caption("Runbooks, KB articles and resolved incidents the guides are grounded in, from local files or ServiceNow.")

q = st.text_input("Search the knowledge base", placeholder="e.g. HikariPool timeout, certificate expired, 429")
if q:
    hits = client.safe(client.get, "/kb/search", q=q) or []
    if not hits:
        st.caption("Nothing relevant.")
    for h in hits:
        with st.container(border=True):
            kind = "Incident" if h["kind"] == "incident" else "KB"
            st.markdown(f"**{h['id']}** · {h['title']}  \n:gray[{kind} · {h['category']} · relevance "
                        f"{h['relevance']:.2f} · {h['source'] or 'local'}]")
            if h["summary"]:
                st.caption(h["summary"])

if client.can("kb_manage"):
    g1, g2 = st.columns(2, gap="large")
    with g1:
        st.subheader("KB gaps", anchor=False)
        st.caption("Templates seen in the last 24 h whose guide found no KB article above the relevance threshold.")
        gaps = client.safe(client.get, "/kb/gaps") or []
        if gaps:
            st.dataframe(pd.DataFrame([{"Template id": x["cluster_id"], "Application": x["service"],
                                        "Template (masked)": x["template"], "Events": x["events"],
                                        "Category": x["category"], "Drafts": x["drafts"]} for x in gaps]),
                         hide_index=True, width="stretch")
        else:
            st.caption("No gaps right now.")
    with g2:
        st.subheader("Drafts awaiting review", anchor=False)
        st.caption("Created when an engineer accepts a guide. Review, edit and publish them in your KB tool.")
        drafts = client.safe(client.get, "/kb/drafts") or []
        if not drafts:
            st.caption("No drafts yet.")
        for dr in drafts[:10]:
            with st.expander(f"{dr['title']} · by {dr['user']}"):
                st.markdown(dr["body"])
    if st.button("Reload knowledge", icon=":material/sync:"):
        out = client.safe(client.post, "/kb/reload")
        if out:
            st.toast(f"Loaded {out['articles']} articles, {out['incidents']} incidents, {out['apps']} applications.")
