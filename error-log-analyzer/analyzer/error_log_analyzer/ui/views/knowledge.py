import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    card,
    chip,
    cite_chip,
    empty_state,
    esc,
    fmt_minutes,
    hhmm,
    icon,
    mini_meter,
    num,
    page_header,
    rich,
    section_title,
    service_colors,
    show,
    svc_label,
    table,
)

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
KIND = {"runbook": ("Runbook", "assignment_return", "accent"), "known_error": ("Known error", "report", "outline"),
        "rca": ("Past incident · RCA", "history", "neutral")}
DRAFT = {"approved": ("good", "check_circle", "Approved"), "rejected": ("critical", "cancel", "Rejected")}

page_header("Knowledge hub", "Runbooks, known errors and past incidents the guides are grounded in, read from local files "
                             "or ServiceNow. Flags show what is outdated or missing; proposals go through a second-person "
                             "review before they are published.")


def draft_status(dr: dict) -> str:
    if dr.get("pending") or dr.get("status") not in DRAFT:
        return chip("Awaiting review", "warning", "hourglass_top")
    tone, ic, lab = DRAFT[dr["status"]]
    return chip(lab, tone, ic)


def draft_meta(dr: dict) -> str:
    bits = [f'by <b>{esc(dr.get("user"))}</b>', esc((dr.get("created_at") or "")[:10]) + " " + esc(hhmm(dr.get("created_at")))]
    if dr.get("cluster_id"):
        bits.append(f'from <span class="mono">{esc(dr["cluster_id"])}</span>')
    if dr.get("category"):
        bits.append(esc(dr["category"]))
    if dr.get("apps"):
        bits.append(", ".join(esc(a) for a in dr["apps"]))
    return " · ".join(bits)


# -- search -----------------------------------------------------------------------------------------------------------------
s1, s2 = st.columns([3, 1.6], vertical_alignment="bottom")
q = s1.text_input("Search the knowledge base", placeholder="e.g. HikariPool timeout, certificate expired, 429",
                  icon=":material/search:", key="kb_q")
kinds = s2.segmented_control("Kind", list(KIND), selection_mode="multi", default=list(KIND), key="kb_kinds",
                             format_func=lambda k: KIND[k][0].split(" · ")[0])
if q:
    hits = client.safe(client.get, "/kb/search", q=q) or []
    hits = [h for h in hits if not kinds or (h.get("kind") or "known_error") in kinds]
    if not hits:
        empty_state("search_off", "Nothing relevant", "Try the exact error text, an exception name or a component, or "
                    "include more kinds.")
    else:
        top = max(float(h.get("relevance") or 0) for h in hits) or 1.0
        items = []
        for h in sorted(hits, key=lambda x: -float(x.get("relevance") or 0)):
            label, ic, tone = KIND.get(h.get("kind") or "", ("Source", "link", "neutral"))
            rel = float(h.get("relevance") or 0)
            extra = ""
            if h.get("minutes_to_resolve") is not None:
                extra += chip(f'resolved in {fmt_minutes(h["minutes_to_resolve"])}', "good", "timer")
            if h.get("updated_at"):
                extra += f'<span class="pbadge">updated {esc(str(h["updated_at"])[:10])}</span>'
            items.append(
                f'<div class="cm-sig" style="grid-template-columns:minmax(0,1fr) 150px;padding:12px 0">'
                f'<span class="nm" style="font-size:14px">{cite_chip(h.get("id"))} {esc(h.get("title"))}</span>'
                f'<span class="val" style="font-weight:500;font-size:12px;color:var(--ink-3)">{mini_meter(rel / top)}'
                f'relevance {rel:.2f}</span>'
                f'<span class="note"><span class="chips" style="margin:4px 0">{chip(label, tone, ic)}'
                f'{chip(h.get("category") or "Uncategorised", "neutral", "category")}{extra}'
                f'<span class="pbadge">{esc(h.get("source") or "local")}</span></span>'
                f'{rich(h.get("summary"), None, bare=False)}</span></div>')
        show(card("".join(items), f"{len(hits)} results", ic="search",
                  sub=f"for “{esc(q)}”, most relevant first · the meter is relative to the best match"))
else:
    st.html(f'<div class="sugg">{icon("tips_and_updates")}Search by error text, exception name, component or symptom. '
            'Results include runbooks, known errors and past incidents with their root cause.</div>')

# -- governance flags, proposals, review ---------------------------------------------------------------------------------------
can_approve, can_propose, can_manage = client.can("kb_approve"), client.can("kb_propose"), client.can("kb_manage")
gov = client.optional("/kb/governance", default=None)
drafts = client.optional("/kb/drafts", default=None) if (can_approve or can_propose or can_manage) else None
pending = [d for d in drafts or [] if d.get("pending") or d.get("status") == "awaiting review"]

names = ["Flags"]
if can_approve or can_manage:
    names.append(f"Review queue · {len(pending)}")
elif can_propose:
    names.append("My proposals")
if can_propose:
    names.append("Propose an update")
tabs = dict(zip(names, st.tabs(names), strict=True)) if len(names) > 1 else {"Flags": st.container()}

with tabs["Flags"]:
    if not gov:
        empty_state("flag", "Knowledge flags are not available yet", "They appear as soon as the API serves /kb/governance.")
    else:
        od, mr, nm = gov.get("outdated") or [], gov.get("missing_runbooks") or [], gov.get("no_match") or []
        st.caption(f'Policy: an article not reviewed for {num(gov.get("review_days"))} days, or one that names only versions '
                   "older than what is deployed, is flagged as outdated.")
        c1, c2 = st.columns(2, gap="medium")
        with c1:
            body = "".join(f'<div class="irow">{cite_chip(x.get("id"))}<div><div class="t">{esc(x.get("title"))}</div>'
                           f'<div class="m">{esc(x.get("reason"))}</div></div><div class="r">'
                           f'{chip("runbook", "accent", "assignment_return") if x.get("runbook") else ""}'
                           f'<span class="muted" style="font-size:11.5px">{esc(x.get("source") or "")}</span></div></div>'
                           for x in od)
            show(card(f'<div class="ilist">{body}</div>' if od else
                      f'<div class="oneline" style="margin:0">{icon("task_alt")}No outdated articles.</div>',
                      "Outdated articles", ic="history_toggle_off",
                      right=chip(f"{len(od)} flagged", "warning" if od else "good", "flag" if od else "check_circle")))
        with c2:
            body = "".join(f'<div class="irow"><span>{svc_label(x.get("service") or "", colors)}</span><div>'
                           f'<div class="m" style="margin-top:2px">{esc(x.get("reason"))}</div></div><div class="r">'
                           f'<span class="age">{num(x.get("active_clusters"))}</span><span class="muted" '
                           f'style="font-size:11px">active</span></div></div>' for x in mr)
            show(card(f'<div class="ilist">{body}</div>' if mr else
                      f'<div class="oneline" style="margin:0">{icon("task_alt")}Every application has a runbook.</div>',
                      "Missing runbooks", ic="menu_book",
                      right=chip(f"{len(mr)} flagged", "warning" if mr else "good", "flag" if mr else "check_circle")))
        section_title("No knowledge match", "signatures in the last 24 h whose guide found no article above the relevance "
                      "threshold; select one to open it and propose an article", ic="search_off",
                      right=chip(f"{len(nm)} gaps", "warning" if nm else "good", "help_center"))
        if nm:
            rows = [{"id": x["cluster_id"],
                     "Template": f'<div class="tpl">{esc(x["template"])}</div><div class="tpl-meta"><span class="mono">'
                                 f'{esc(x["cluster_id"])}</span>{svc_label(x["service"], colors)}</div>',
                     "Events": num(x.get("events")), "Category": esc(x.get("category") or "Unclassified"),
                     "Proposals": (chip(f"{x['drafts']} proposed", "accent", "edit_note") if x.get("drafts")
                                   else '<span class="muted">none</span>')} for x in nm]
            clicked = table([("Template", ""), ("Events", "num"), ("Category", "wrap"), ("Proposals", "nowrap")], rows,
                            key="kb_gaps", row_id="id")
            if clicked:
                st.session_state["cluster"] = clicked
                st.switch_page("views/guide.py")
        else:
            empty_state("task_alt", "No gaps right now", "Every recent signature's guide is grounded in an article.")
    if can_manage and st.button("Reload knowledge", icon=":material/sync:", help="Re-read the KB files and ServiceNow"):
        out = client.safe(client.post, "/kb/reload")
        if out:
            st.toast(f"Loaded {out['articles']} articles, {out['incidents']} incidents, {out['apps']} applications.")

if len(names) > 1 and names[1] != "Propose an update":
    with tabs[names[1]]:
        if drafts is None:
            empty_state("edit_note", "Proposals are not available yet", "They appear as soon as the API serves /kb/drafts.")
        elif can_approve or can_manage:
            st.caption("A second person must approve: you cannot approve your own proposal. Approved updates are written "
                       "as KB-U#### articles and become searchable at once.")
            if not pending:
                empty_state("inbox", "Nothing awaiting review", "Proposals from engineers and accepted guides appear here.")
            me = (st.session_state.get("user") or {}).get("username")
            for dr in pending:
                with st.container(key=f"card_draft_{dr['id']}"):
                    st.html(f'<div class="card-h"><span class="t">{icon("edit_note")}{esc(dr.get("title"))}</span>'
                            f'<span class="r">{draft_status(dr)}</span></div>'
                            f'<div class="muted" style="font-size:12px;margin:-4px 0 8px 0">{draft_meta(dr)}</div>')
                    with st.expander("Read the proposal", expanded=len(pending) == 1):
                        st.markdown(dr.get("body") or "")
                    own = dr.get("user") == me
                    if can_approve:
                        note = st.text_input("Review note (optional)", key=f"kbn_{dr['id']}", disabled=own,
                                             placeholder="e.g. Checked against the 2.3.1 change record")
                        b1, b2, _ = st.columns([1, 1, 3])
                        for col, decision, label, ic, kind in ((b1, "approve", "Approve and publish", "check", "primary"),
                                                               (b2, "reject", "Reject", "close", "secondary")):
                            if col.button(label, key=f"kb_{decision}_{dr['id']}", icon=f":material/{ic}:", type=kind,
                                          disabled=own, help="You cannot review your own proposal" if own else None):
                                try:
                                    out = client.post(f"/kb/drafts/{dr['id']}/review", {"decision": decision, "note": note or None})
                                except client.ApiError as exc:
                                    st.error(exc.detail, icon=":material/error:")
                                else:
                                    st.toast(f"Published as {out.get('kb_id')}." if decision == "approve" else "Rejected.",
                                             icon=":material/check:")
                                    st.rerun()
        else:
            st.caption("Your proposals and what the knowledge managers decided.")
            for dr in pending:
                st.html(f'<div class="irow"><span>{draft_status(dr)}</span><div><div class="t">{esc(dr.get("title"))}</div>'
                        f'<div class="m">{draft_meta(dr)}</div></div><span></span></div>')
        reviewed = [d for d in drafts or [] if d not in pending]
        if reviewed:
            st.html('<div class="eyebrow" style="margin:16px 0 4px 0">Reviewed</div>')
            rows = [{"Proposal": f'<b>{esc(d.get("title"))}</b><div class="muted" style="font-size:11.5px;margin-top:2px">'
                                 f'{draft_meta(d)}</div>',
                     "Decision": draft_status(d), "Reviewer": esc(d.get("reviewer") or "–"),
                     "Note": esc(d.get("review_note") or ""),
                     "Article": cite_chip(d["kb_id"]) if d.get("kb_id") else '<span class="muted">–</span>'}
                    for d in reviewed[:25]]
            table([("Proposal", ""), ("Decision", "nowrap"), ("Reviewer", "nowrap"), ("Note", "wrap"),
                   ("Article", "nowrap")], rows, key="kb_reviewed")
        elif not (can_approve or can_manage) and not pending:
            empty_state("edit_note", "No proposals yet", "Propose an update in the next tab or from the incident workspace.")

if can_propose:
    with tabs["Propose an update"], st.form("kb_propose", border=False):
        st.caption("Suggest a new article or a correction. A knowledge manager reviews it before it is published. From an "
                   "incident, use Propose KB update in the incident workspace to start from its guide.")
        title = st.text_input("Title", max_chars=200, placeholder="e.g. HikariCP pool exhausted after a pool-size change")
        f1, f2, f3 = st.columns([1.2, 1.6, 1])
        cat = f1.selectbox("Category", ["(not set)"] + meta["categories"])
        apps = f2.multiselect("Applications", meta["services"], placeholder="Which applications it applies to")
        cid = f3.text_input("From incident (optional)", placeholder="tpl-0016")
        body = st.text_area("Article", height=220, max_chars=50000,
                            placeholder="Symptom, cause, how to confirm it (read-only checks), the fix, and how to verify.")
        if st.form_submit_button("Send for review", type="primary", icon=":material/send:"):
            if len(title.strip()) < 3 or len(body.strip()) < 10:
                st.error("A title (3+ characters) and an article (10+ characters) are needed.", icon=":material/error:")
            else:
                try:
                    out = client.post("/kb/drafts", {"title": title.strip(), "body": body.strip(),
                                                     "cluster_id": cid.strip() or None,
                                                     "category": None if cat == "(not set)" else cat, "apps": apps or None})
                except client.ApiError as exc:
                    if exc.status in client.NOT_LIVE:
                        st.info("Knowledge proposals are not available on this API build yet.", icon=":material/info:")
                    else:
                        st.error(exc.detail, icon=":material/error:")
                else:
                    st.success(f"Sent for review (proposal #{out.get('id')}). A knowledge manager will approve or reject it.",
                               icon=":material/send:")
