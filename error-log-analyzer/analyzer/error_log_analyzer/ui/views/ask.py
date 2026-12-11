import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import chip, esc, icon, num, page_header

meta = st.session_state["meta"]
head_l, head_r = st.columns([3.2, 1], vertical_alignment="bottom")
with head_l:
    page_header("Ask the logs", "Plain-English questions, answered with read-only tools. Every query that ran is shown, "
                                "including the native Splunk SPL, Elasticsearch DSL or LogQL when live platforms are queried.")
with head_r:
    live = st.toggle("Query live platforms", disabled=not client.can("query_sources"),
                     help="Also run the query on Splunk / Elastic / Loki (SRE and admin roles)")
    if st.button("Clear conversation", type="tertiary", icon=":material/delete_sweep:"):
        st.session_state["chat"] = []

chat = st.session_state.setdefault("chat", [])
svc = meta["services"][0] if meta["services"] else "payments-api"
suggestions = [(f"How many errors did {svc} log in the last 2 hours?", "bar_chart"),
               ("What are the top errors right now?", "format_list_numbered"),
               ("What was deployed in the last 24 hours?", "rocket_launch"),
               ("How do I fix connection pool exhaustion?", "build")]
if not chat and not st.session_state.get("pending_q"):
    st.html(f'<div class="sugg">{icon("tips_and_updates")}Try one of these, or type your own question below</div>')
    cols = st.columns(len(suggestions))
    for col, (s, ic) in zip(cols, suggestions, strict=True):
        if col.button(s, width="stretch", icon=f":material/{ic}:", key=f"sugg_{ic}"):
            st.session_state["pending_q"] = s
            st.rerun()


CITE = {"log": ("receipt_long", "Log line"), "cluster": ("fact_check", "Incident"), "kb": ("menu_book", "KB article"),
        "incident": ("history", "Past incident"), "deployment": ("rocket_launch", "Deployment")}
LANG = {"SPL": "sql", "LogQL": "text", "Query DSL": "json"}


def open_citation(c: dict) -> None:
    if c.get("kind") == "cluster":
        st.session_state["cluster"] = c["id"]
        st.switch_page("views/guide.py")
    st.session_state["kb_q"] = c["id"]
    st.switch_page("views/knowledge.py")


def show_citations(out: dict, idx: int) -> None:
    cits = out.get("citations") or []
    if not cits:
        return
    passive = [c for c in cits if c.get("kind") not in ("cluster", "kb", "incident")]
    active = [c for c in cits if c.get("kind") in ("cluster", "kb", "incident")]
    st.html('<div class="eyebrow" style="margin:6px 0 2px 0">Sources</div>')
    if active:
        with st.container(horizontal=True, key=f"cits_{idx}"):
            for i, c in enumerate(active[:12]):
                ic, lab = CITE[c["kind"]]
                if st.button(f'{c["id"]}', key=f"cit_{idx}_{i}", icon=f":material/{ic}:", type="secondary",
                             help=f'{lab}: {c.get("title") or ""} · open it'):
                    open_citation(c)
    if passive:
        st.html('<div class="chips">' + "".join(
            chip(c.get("id") or "", "outline", CITE.get(c.get("kind"), ("link", ""))[0],
                 title=f'{c.get("title") or ""}{" · relevance " + format(float(c["relevance"]), ".2f") if c.get("relevance") else ""}')
            for c in passive[:12]) + "</div>")


def show_translated(out: dict, idx: int) -> None:
    tr = out.get("translated") or []
    if not tr:
        return
    with st.expander("The same question as native queries · Splunk, Elasticsearch, Loki", icon=":material/translate:"):
        st.caption("Paste these into the platform's own search to check the answer at the source. The analyzer only "
                   "reads; it never runs a query that changes anything.")
        tabs = st.tabs([f'{t.get("platform")} · {t.get("language")}' for t in tr])
        for tab, t in zip(tabs, tr, strict=True):
            with tab:
                if not t.get("connected"):
                    st.html(f'<div class="chips" style="margin-bottom:6px">{chip("Not connected: example connection settings", "outline", "link_off")}</div>')
                elif t.get("source"):
                    st.html(f'<div class="chips" style="margin-bottom:6px">{chip("Connected: " + str(t["source"]), "good", "link")}</div>')
                st.code(t.get("query") or "", language=LANG.get(t.get("language"), "text"), wrap_lines=True)
                if t.get("note"):
                    st.caption(t["note"])


def show_answer(out: dict, expanded: bool = False, idx: int = 0) -> None:
    if out.get("scope"):
        sc = out["scope"]
        label = ", ".join(sc) if isinstance(sc, list) else str(sc)
        st.html(f'<div class="chips" style="margin-bottom:4px">{chip("Limited to " + label, "accent", "lock_person")}</div>')
    st.markdown(out.get("answer") or "")
    if out.get("note"):
        st.caption(out["note"])
    show_citations(out, idx)
    show_translated(out, idx)
    calls = out.get("tool_calls") or []
    if not calls:
        return
    model = f"LLM {out['model']}" if out.get("model") else "offline planner, no LLM"
    with st.expander(f"How I got this · {len(calls)} read-only tool call{'s' if len(calls) != 1 else ''} · {model}",
                     expanded=expanded, icon=":material/manage_search:"):
        steps = []
        for c in calls:
            args = ", ".join(f'{esc(k)}=<span style="color:var(--ink)">{esc(repr(v))}</span>'
                             for k, v in (c.get("args") or {}).items() if v not in (None, ""))
            qs = []
            for q in c.get("queries") or []:
                if "rows" in q:
                    rows = f'<span class="rows">{num(q["rows"])} rows</span>'
                else:
                    rows = f'<span class="rows err">failed: {esc(q.get("error"))}</span>'
                qs.append(f'<div class="q"><div class="qh">{icon("database")}<b>{esc(q.get("system"))}</b>{rows}</div>'
                          f'<pre>{esc(q.get("query"))}</pre></div>')
            steps.append(f'<div class="tstep"><div class="tt"><b>{esc(c.get("tool"))}</b>'
                         f'<span class="args">({args})</span> → {esc(c.get("summary"))}</div>{"".join(qs)}</div>')
        tokens = f" · {num(out.get('tokens'))} tokens" if out.get("tokens") else ""
        st.html(f'<div class="trace">{"".join(steps)}</div><div class="foot">{icon("policy")}Read-only tools; this '
                f'question and every query are in the audit log{esc(tokens)}.</div>')


last_assistant = max((i for i, m in enumerate(chat) if m["role"] == "assistant"), default=-1)
for i, m in enumerate(chat):
    with st.chat_message(m["role"], avatar=":material/person:" if m["role"] == "user" else ":material/manage_search:"):
        if m["role"] == "assistant":
            show_answer(m["out"], expanded=i == last_assistant, idx=i)
        else:
            st.markdown(m["content"])

q = st.chat_input("e.g. how many timeout errors in payments-api in prod over the last 3 days?")
q = q or st.session_state.pop("pending_q", None)
if q:
    chat.append({"role": "user", "content": q})
    with st.chat_message("user", avatar=":material/person:"):
        st.markdown(q)
    with st.chat_message("assistant", avatar=":material/manage_search:"):
        with st.spinner("Looking it up…"):
            history = [{"role": m["role"], "content": m.get("content") or m["out"]["answer"]} for m in chat[:-1]]
            out = client.safe(client.post, "/ask", {"question": q, "live": live, "history": history})
        if out:
            show_answer(out, expanded=True, idx=len(chat))
            chat.append({"role": "assistant", "out": out})
if chat:
    st.html(f'<div class="chips" style="margin-top:6px">{chip("Answers come from ingested, masked events", "outline", "shield")}'
            + (chip("Live platforms queried too", "accent", "cloud_sync") if live else
               chip("Live platform queries need the SRE or admin role", "outline", "lock")
               if not client.can("query_sources") else "") + '</div>')
