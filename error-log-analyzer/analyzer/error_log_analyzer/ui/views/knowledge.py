import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    card,
    chip,
    cite_chip,
    empty_state,
    esc,
    icon,
    mini_meter,
    num,
    page_header,
    rich,
    service_colors,
    show,
    svc_label,
    table,
)

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
page_header("Knowledge", "Runbooks, KB articles and resolved incidents the guides are grounded in, read from local files "
                         "or ServiceNow. Gaps and drafts close the loop: an accepted guide becomes a KB draft for review.")

q = st.text_input("Search the knowledge base", placeholder="e.g. HikariPool timeout, certificate expired, 429",
                  icon=":material/search:")
if q:
    hits = client.safe(client.get, "/kb/search", q=q) or []
    if not hits:
        empty_state("search_off", "Nothing relevant", "Try the exact error text, an exception name or a component.")
    else:
        kinds = {"incident": ("Incident", "history"), "kb": ("KB article", "menu_book"), "runbook": ("Runbook", "assignment_return")}
        items = []
        # Highest relevance first, so the order matches the meters (stable for ties).
        for h in sorted(hits, key=lambda x: -float(x.get("relevance") or 0)):
            kind = "runbook" if str(h.get("id", "")).startswith("RB-") else h.get("kind", "kb")
            label, ic = kinds.get(kind, ("Source", "link"))
            rel = float(h.get("relevance") or 0)
            items.append(
                f'<div class="cm-sig" style="grid-template-columns:minmax(0,1fr) 150px;padding:12px 0">'
                f'<span class="nm" style="font-size:14px">{cite_chip(h.get("id"))} {esc(h.get("title"))}</span>'
                f'<span class="val" style="font-weight:500;font-size:12px;color:var(--ink-3)">{mini_meter(min(rel * 4, 1))}'
                f'relevance {rel:.2f}</span>'
                f'<span class="note"><span class="chips" style="margin:4px 0">{chip(label, "outline", ic)}'
                f'{chip(h.get("category") or "Uncategorised", "neutral", "category")}'
                f'<span class="pbadge">{esc(h.get("source") or "local")}</span></span>'
                f'{rich(h.get("summary"), None, bare=False)}</span></div>')
        show(card("".join(items), f"{len(hits)} results", ic="search", sub=f"for “{esc(q)}”, ranked by relevance"))
else:
    st.html(f'<div class="sugg">{icon("tips_and_updates")}Search by error text, exception name, component or symptom. '
            'Results include KB articles, runbooks and resolved incidents.</div>')

if client.can("kb_manage"):
    g1, g2 = st.columns([1.5, 1], gap="large")
    with g1:
        st.html(f'<div class="card-h" style="margin:14px 0 8px 0"><span class="t" style="font-size:15.5px">'
                f'{icon("help_center")}KB gaps</span><span class="s">templates seen in the last 24 h whose guide found no KB '
                f'article above the relevance threshold</span></div>')
        gaps = client.safe(client.get, "/kb/gaps") or []
        if gaps:
            rows = [{
                "id": x["cluster_id"],
                "Template": f'<div class="tpl">{esc(x["template"])}</div><div class="tpl-meta"><span class="mono">'
                            f'{esc(x["cluster_id"])}</span>{svc_label(x["service"], colors)}</div>',
                "Events": num(x.get("events")),
                "Category": esc(x.get("category") or "Unclassified"),
                "Drafts": (chip(f"{x['drafts']} draft", "accent", "edit_note") if x.get("drafts")
                           else '<span class="muted">none</span>'),
            } for x in gaps]
            clicked = table([("Template", ""), ("Events", "num"), ("Category", "wrap"), ("Drafts", "nowrap")], rows,
                            key="kb_gaps", row_id="id", caption="Select a gap to open its guide; accepting it creates a draft.")
            if clicked:
                st.session_state["cluster"] = clicked
                st.switch_page("views/guide.py")
        else:
            empty_state("task_alt", "No gaps right now", "Every recent template's guide is grounded in a KB article.")
    with g2:
        st.html(f'<div class="card-h" style="margin:14px 0 8px 0"><span class="t" style="font-size:15.5px">'
                f'{icon("edit_note")}Drafts awaiting review</span><span class="s">created when a guide is accepted</span></div>')
        drafts = client.safe(client.get, "/kb/drafts") or []
        if not drafts:
            empty_state("draft", "No drafts yet", "Accept a guide to create one; review, edit and publish it in your KB tool.")
        for dr in drafts[:10]:
            with st.expander(f"{dr['title']} · by {dr['user']}", icon=":material/description:"):
                st.markdown(dr["body"])
        if st.button("Reload knowledge", icon=":material/sync:"):
            out = client.safe(client.post, "/kb/reload")
            if out:
                st.toast(f"Loaded {out['articles']} articles, {out['incidents']} incidents, {out['apps']} applications.")
