import streamlit as st

import mock_data as md
from components import sample_data_note

st.title("Ask the logs")
st.caption("Plain-language questions become read-only MCP queries and KB searches. "
           "Every answer shows the query it ran and its sources.")

if "chat" not in st.session_state:
    st.session_state.chat = list(md.CHAT)


def render(msg: dict) -> None:
    with st.chat_message(msg["role"], avatar=":material/person:" if msg["role"] == "user" else ":material/troubleshoot:"):
        st.markdown(msg["content"])
        if msg.get("query"):
            with st.expander(f":material/terminal: Query run · {msg['query_label']}", expanded=True):
                st.code(msg["query"], language="sql" if "LogQL" in msg["query_label"] else "python")
        if msg.get("table") is not None:
            st.dataframe(msg["table"].set_index(msg["table"].columns[0]).T, width="stretch")
        if msg.get("sources"):
            st.caption("Sources: " + " · ".join(msg["sources"]))


for m in st.session_state.chat:
    render(m)

if prompt := st.chat_input("Ask about the logs or the knowledge base…"):
    st.session_state.chat.append({"role": "user", "content": prompt})
    st.session_state.chat.append({
        "role": "assistant",
        "content": "*(Mockup)* In the built app this question goes to the LangGraph agent, which picks an "
                   "allowed read-only tool (LogQL, SPL, ES|QL or KB search), runs it within the time and row "
                   "limits, and answers only from what comes back.",
        "query_label": "not run in the mockup", "query": "# the generated query appears here",
        "sources": ["none"],
    })
    st.rerun()

st.caption(":material/lock: Read-only. Queries are capped at 24 hours and 5,000 rows. Client scope comes from your login, not from the question.")
sample_data_note()
