import html

import streamlit as st

from error_log_analyzer.ui import client

meta = st.session_state["meta"]
st.title("Ask the logs")
st.caption("Plain-English questions, answered with read-only tools. Every query that ran is shown, including the "
           "native Splunk SPL, Elasticsearch DSL or LogQL when live platforms are queried.")

c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
live = c2.toggle("Query live platforms", disabled=not client.can("query_sources"),
                 help="Also run the query on Splunk / Elastic / Loki (SRE and admin roles)")
if c1.button("Clear conversation", type="tertiary", icon=":material/delete_sweep:"):
    st.session_state["chat"] = []

chat = st.session_state.setdefault("chat", [])
svc = meta["services"][0] if meta["services"] else "payments-api"
suggestions = [f"How many errors did {svc} log in the last 2 hours?", "What are the top errors right now?",
               "What was deployed in the last 24 hours?", "How do I fix connection pool exhaustion?"]
if not chat:
    cols = st.columns(len(suggestions))
    for col, s in zip(cols, suggestions):
        if col.button(s, width="stretch"):
            st.session_state["pending_q"] = s
            st.rerun()


def show_answer(out: dict) -> None:
    st.markdown(out["answer"])
    if out.get("note"):
        st.caption(out["note"])
    calls = out.get("tool_calls", [])
    if calls:
        with st.expander(f"How I got this · {len(calls)} tool call(s) · "
                         f"{'LLM: ' + out['model'] if out.get('model') else 'offline planner'}"):
            for c in calls:
                args = ", ".join(f"{k}={v!r}" for k, v in c["args"].items() if v not in (None, ""))
                st.markdown(f"**{c['tool']}**({args}) → {c['summary']}")
                for q in c.get("queries", []):
                    rows = f"{q['rows']} rows" if "rows" in q else f"failed: {q.get('error')}"
                    st.html(f'<div style="margin:2px 0 8px 0"><span class="chip">{html.escape(q["system"])}</span>'
                            f' {rows}<div class="query">{html.escape(q["query"])}</div></div>')


for m in chat:
    with st.chat_message(m["role"]):
        if m["role"] == "assistant":
            show_answer(m["out"])
        else:
            st.markdown(m["content"])

q = st.chat_input("e.g. how many timeout errors in payments-api in prod over the last 3 days?")
q = q or st.session_state.pop("pending_q", None)
if q:
    chat.append({"role": "user", "content": q})
    with st.chat_message("user"):
        st.markdown(q)
    with st.chat_message("assistant"):
        with st.spinner("Looking it up…"):
            history = [{"role": m["role"], "content": m.get("content") or m["out"]["answer"]} for m in chat[:-1]]
            out = client.safe(client.post, "/ask", {"question": q, "live": live, "history": history})
        if out:
            show_answer(out)
            chat.append({"role": "assistant", "out": out})
