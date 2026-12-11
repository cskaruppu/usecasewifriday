import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    BANDS,
    band_chip,
    blast_radius,
    card,
    chip,
    cite_chip,
    cited_ids,
    cites,
    confidence_meter,
    decision_strip,
    deployment_marker,
    empty_state,
    esc,
    hhmm,
    html_with_copy,
    icon,
    impact_panel,
    k8s_panel,
    log_view,
    notice,
    novelty_chip,
    num,
    page_header,
    platform_badge,
    rich,
    service_colors,
    sev_chip,
    severity_explainer,
    show,
    similar_summary,
    timeline_html,
    trend_chip,
)

try:  # the interactive service map (Neo4j-style); the static blast-radius path is the fallback
    from error_log_analyzer.ui.incident_graph import render_incident_graph
except Exception:  # noqa: BLE001
    render_incident_graph = None

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
svc = None if st.session_state.get("service", "All applications") == "All applications" else st.session_state["service"]
rows = [r for r in client.safe(client.get, "/clusters", service=svc, window=max(st.session_state.get("window", 60), 1440))
        or [] if client.in_tenant(r)]
options = [r["cluster_id"] for r in rows]
labels = {r["cluster_id"]: f"{r['cluster_id']} · {r['service']} · {r['template'][:56]}" for r in rows}
wanted = st.query_params.get("cluster") or st.session_state.get("cluster")
if wanted and wanted not in options:
    options.insert(0, wanted)
    labels[wanted] = wanted
if not options:
    page_header("Incident workspace", "Everything about one incident: evidence, service map, SLA risk and a cited guide.")
    empty_state("fact_check", "No error templates yet", "Open Live triage once logs arrive, or upload a file in "
                "Upload and analyze.")
    st.stop()

top_l, top_r = st.columns([3, 1.25], vertical_alignment="top")
cid = top_r.selectbox("Error template", options, index=options.index(wanted) if wanted in options else 0,
                      format_func=lambda c: labels.get(c, c))
st.session_state["cluster"] = cid
st.query_params["cluster"] = cid

with st.spinner("Building the evidence pack and writing the guide…"):
    d = client.safe(client.get, f"/clusters/{cid}")
if d is None:
    st.stop()
c, g = d.get("cluster") or {}, d.get("guide")
severity = d.get("severity") or (g or {}).get("severity") or "P4"
with top_l:
    heading = ((g or {}).get("summary") or c.get("template") or cid).strip()
    if len(heading) > 150:
        heading = heading[:147].rstrip() + "…"
    page_header(heading, crumbs=["Operate", "Incident workspace", f"{cid} · {c.get('service', '')}"])

if g is None:
    st.html(f'<div class="chips" style="margin:6px 0 14px 0">{sev_chip(severity, True)}'
            f'{chip(c.get("category") or "Unclassified", "outline", "category")}</div>')
    empty_state("hourglass_empty", "No guide yet for this template",
                "Your role can read guides but not generate them. An engineer, SRE or administrator opening this "
                "template writes one.")
    st.stop()

conf = g.get("confidence") or {}
score = float(conf.get("score") or 0.0)
low = conf.get("band") == "low"
lines = d.get("lines") or []
targets = {ln["id"] for ln in lines if ln.get("id")}

# claim labels -> which log lines they cite (drawn in the log view's margin)
refs: dict[str, list[str]] = {}


def _ref(ids, label: str) -> None:
    for i in ids or []:
        if i and i.startswith("log:"):
            refs.setdefault(i, [])
            if label not in refs[i]:
                refs[i].append(label)


_ref(cited_ids(g.get("probable_root_cause")), "RC")
for i, h in enumerate(g.get("hypotheses") or [], 1):
    _ref(h.get("evidence"), f"H{i}")
for i, r in enumerate(g.get("fix_rationale") or [], 1):
    _ref(cited_ids(r), f"F{i}")
for i, s in enumerate(g.get("resolution_steps") or [], 1):
    _ref([s.get("source")] + cited_ids(s.get("action")), f"S{i}")
for h in (d.get("correlation") or {}).get("hops") or []:
    _ref(h.get("evidence"), "BR")

# -- chips and actions --------------------------------------------------------------------------------------------
dep = d.get("deployment") or {}
gen = g.get("generated_by") or "evidence"
chip_row = [sev_chip(severity, True), chip(g.get("category") or "Unclassified", "outline", "category"),
            band_chip(conf.get("band"), score)]
nov = d.get("novelty") or {}
if nov.get("status") in ("new", "new_known"):
    chip_row.append(novelty_chip(nov["status"]))
if d.get("new_since_deploy") and dep:
    chip_row.append(chip(f"New since {dep.get('version')}", "accent", "new_releases"))
if d.get("client"):
    chip_row.append(chip(d["client"], "outline", "apartment", title="Client (tenant)"))
impact = d.get("impact") or {}
if impact.get("trend"):
    chip_row.append(trend_chip(impact["trend"]))
chip_row.append(chip("Written by LLM" if gen.startswith("llm") else "Evidence mode · no LLM", "neutral", "psychology",
                     title=gen))
st.html(f'<div class="chips" style="margin:2px 0 12px 0">{"".join(chip_row)}</div>')
mark = deployment_marker(d.get("deployment_marker"), dep)
if mark:
    st.html(mark)

if d.get("injection"):
    pats = ", ".join((d["injection"] or {}).get("patterns", []))
    notice("critical", "gpp_maybe", f"<b>Prompt-injection attempt in these log lines.</b> Patterns: {esc(pats)}. The text "
           "was passed to the reasoner as untrusted data and no instruction in it was followed.")

HANDOFF = {"servicenow": ("Create ServiceNow incident", "confirmation_number"), "teams": ("Post to Teams", "forum")}


@st.dialog("Hand off", width="large")
def handoff_dialog(target: str, cluster_id: str) -> None:
    title, ic = HANDOFF[target]
    st.html(f'<div class="card-h" style="margin:0 0 6px 0"><span class="t">{icon(ic)}{esc(title)}</span>'
            f'<span class="r">{chip("Nothing is executed", "outline", "front_hand")}</span></div>')
    try:
        pv = client.post(f"/clusters/{cluster_id}/handoff/preview", {"target": target})
    except client.ApiError as exc:
        st.error(exc.detail, icon=":material/error:")
        return
    notice("deploy", "info", esc(pv.get("notice") or "Nothing is sent until you press Send. The analyzer only creates a "
                                                      "ticket or posts a message; it never runs any of the steps."))
    st.html(f'<div class="kv" style="margin:4px 0 8px 0"><div class="k">Sends to</div><div class="v mono">'
            f'{esc(pv.get("endpoint") or "–")}</div><div class="k">Title</div><div class="v">{esc(pv.get("title") or "")}'
            f'</div></div>')
    ex = pv.get("existing")
    if ex:
        notice("serious", "confirmation_number", f'<b>{esc(ex.get("ref") or "A ticket")} is still open</b> for this incident '
               f'(status {esc(ex.get("status") or "?")}). Sending again returns it instead of creating a duplicate, '
               "unless you tick “Create another ticket”.")
    st.code(pv.get("text") or "", language=None, wrap_lines=True)
    with st.expander("Exact payload", icon=":material/data_object:"):
        st.json(pv.get("payload") or {}, expanded=False)
    force = st.checkbox("Create another ticket", key=f"ho_force_{target}") if ex else False
    if not pv.get("configured"):
        st.caption("This target is not configured yet: an administrator adds it on the Integrations page.")
    if st.button("Send", type="primary", icon=":material/send:", disabled=not pv.get("configured"), key=f"ho_send_{target}"):
        try:
            out = client.post(f"/clusters/{cluster_id}/handoff", {"target": target, "force": bool(force)})
        except client.ApiError as exc:
            st.error(exc.detail, icon=":material/error:")
            return
        ref = out.get("number") or ""
        url = out.get("url")
        if out.get("result") == "existing":
            st.info(out.get("message") or f"{ref} is still open; it was not created again.", icon=":material/info:")
        elif target == "teams":
            st.success("Posted to Teams.", icon=":material/check:")
        else:
            st.success(f"Created {ref}." + (f" [Open it]({url})" if url else ""), icon=":material/check:")
        st.session_state["handoff_done"] = True


with st.container(horizontal=True, key="guide_actions"):
    if client.can("feedback"):
        with st.popover("Accept", type="secondary" if low else "primary", icon=":material/thumb_up:"):
            st.caption("Accepting records that the guide was right. It also feeds the time-saved figure in Insights.")
            manual = st.number_input("Without this guide, how long would the diagnosis have taken? (minutes, optional)",
                                     min_value=0, max_value=10080, value=None, step=5, placeholder="e.g. 90",
                                     key=f"manual_{cid}")
            if st.button("Accept guide", type="primary", icon=":material/check:", key=f"accept_{cid}"):
                body = {"action": "accept"}
                if manual is not None:
                    body["manual_minutes"] = manual
                out = client.safe(client.post, f"/clusters/{cid}/feedback", body)
                if out:
                    st.toast("Accepted. A KB draft was created for review." if out.get("draft") else "Accepted.",
                             icon=":material/check:")
        with st.popover("Correct", icon=":material/edit:"):
            cat = st.selectbox("Right category", meta["categories"],
                               index=meta["categories"].index(g["category"]) if g.get("category") in meta["categories"] else 0)
            note = st.text_area("What was the actual cause or fix?", max_chars=2000)
            if st.button("Submit correction", type="primary"):
                out = client.safe(client.post, f"/clusters/{cid}/feedback",
                                  {"action": "correct", "category": cat, "note": note or None})
                if out:
                    n = len(out.get("reclassified", []))
                    st.toast(f"Learned. Guide rewritten{f'; {n} similar template(s) re-classified' if n else ''}.",
                             icon=":material/school:")
                    st.rerun()
        if st.button("Reject", icon=":material/thumb_down:"):
            if client.safe(client.post, f"/clusters/{cid}/feedback", {"action": "reject"}):
                st.toast("Recorded. Rejections lower trust in similar guides in the calibration view.")
    if client.can("analyze") and st.button("Regenerate", icon=":material/refresh:"):
        client.safe(client.post, f"/clusters/{cid}/guide")
        st.rerun()
    if client.can("kb_propose"):
        with st.popover("Propose KB update", icon=":material/edit_note:"):
            st.caption("Suggest a new or corrected knowledge article from this incident. A knowledge manager reviews "
                       "it before anything is published.")
            kb_title = st.text_input("Title", value=(g.get("summary") or "")[:120], key=f"kbt_{cid}")
            steps_txt = "\n".join(f"{i}. {s_.get('action')}" for i, s_ in enumerate(g.get("resolution_steps") or [], 1))
            kb_body = st.text_area("What should the article say?", height=180, key=f"kbb_{cid}",
                                   value=f"Symptom: {c.get('template', '')}\n\nCause: {g.get('probable_root_cause') or ''}"
                                         f"\n\nSteps:\n{steps_txt}")
            if st.button("Send for review", type="primary", icon=":material/send:", key=f"kbs_{cid}"):
                try:
                    client.post("/kb/drafts", {"cluster_id": cid, "title": kb_title, "body": kb_body,
                                               "category": g.get("category"), "apps": [c.get("service")]})
                except client.ApiError as exc:
                    if exc.status in client.NOT_LIVE:
                        st.info("Knowledge proposals are not available on this API build yet.", icon=":material/info:")
                    else:
                        st.error(exc.detail, icon=":material/error:")
                else:
                    st.toast("Sent to the knowledge managers' review queue.", icon=":material/send:")
    if client.can("handoff"):
        targets_ = {t["target"]: t for t in client.optional("/handoff/targets", default=[]) or []}
        for tgt, (lab, ic) in HANDOFF.items():
            if tgt in targets_ and st.button(lab, icon=f":material/{ic}:", key=f"ho_{tgt}",
                                             help=targets_[tgt].get("detail") or "Preview first; nothing is sent until you press Send"):
                handoff_dialog(tgt, cid)
    with st.popover("Developer handoff", icon=":material/content_copy:"):
        st.caption("Plain-text note for the owning team's ticket. Copy with the icon at the top right.")
        st.code(g.get("handoff_note") or f"{g.get('summary')}\nTemplate {cid}", language=None, wrap_lines=True)

if low:
    notice("critical", "outgoing_mail",
           f"<b>Low confidence ({score:.2f}): hypotheses only.</b> Escalate to "
           f"<b>{esc(g.get('escalate_to') or 'the owning team')}</b> with the developer handoff note. The diagnostic "
           "steps are safe to run; no change step is suggested until the cause is confirmed.")
elif conf.get("band") == "medium":
    notice("serious", "rule", f"<b>Medium confidence ({score:.2f}): verify first.</b> Run the read-only checks and "
           "confirm the cause before any change step.")

# -- decision strip: who acts, SLA risk, seen before -----------------------------------------------------------------
strip_html = decision_strip(d.get("routing"), d.get("sla"), d.get("novelty"), d.get("similar"))
if strip_html:
    st.html(strip_html)

# -- assessment strip: why this severity, if not fixed, how sure ------------------------------------------------------
sev_html = severity_explainer(d.get("severity_detail"), severity)
imp_html = impact_panel(impact or None, targets)
strip = []
if sev_html:
    strip.append(card(sev_html, f"Why {severity}", ic="priority_high", sub="severity points"))
if imp_html:
    strip.append(card(imp_html, "If not fixed", ic="hourglass_bottom", right=trend_chip(impact.get("trend"))))
strip.append(card(confidence_meter(conf), "Confidence", ic="verified",
                  sub=f"weakest: {esc(conf.get('weakest') or '–')}"))
cols_css = {3: "1fr 1.3fr 1fr", 2: "1fr 1fr", 1: "1fr"}[len(strip)]
st.html(f'<div style="display:grid;grid-template-columns:{cols_css};gap:14px;'
        f'align-items:stretch;margin:6px 0 2px 0" class="strip">{"".join(strip)}</div>'
        '<style>.strip > .card {height: 100%; box-sizing: border-box;}</style>')

# -- service map: where it started and how it spread (full width) ------------------------------------------------------
corr = d.get("correlation") or {}
method = corr.get("method")
map_tag = ""
if method == "time+dependency":
    map_tag = chip("Probable, not proven", "warning", "help", title="No shared trace ids; linked by timing and the CMDB")
elif method in ("trace", "trace+time"):
    map_tag = chip(f"{num(corr.get('traces'))} shared traces", "outline", "link")
graph = d.get("graph")
if render_incident_graph is not None and graph and len(graph.get("nodes") or []) >= 2:
    st.html(f'<div class="svcmap-h"><span class="t">{icon("hub")}Service map: where it started and how it spread</span>'
            f'<span class="s">topology and dependency view · drag nodes, scroll to zoom, click for properties</span>'
            f'<span class="r">{map_tag}</span></div>')
    render_incident_graph(graph, height=580, key=cid)
else:
    path = blast_radius(corr, colors, targets)
    if path:
        show(card(path, "Service map: where it started and how it spread", ic="hub",
                  sub="origin → affected services, first error per hop", right=map_tag))

hop_notes = [h for h in corr.get("hops") or [] if h.get("timing_note")]
if hop_notes and render_incident_graph is not None and graph and len(graph.get("nodes") or []) >= 2:
    notice("serious", "history", "<b>A service logged errors before the origin.</b> "
           + " ".join(f'{esc(h.get("service"))}: {esc(h["timing_note"])}' for h in hop_notes))

# -- unified timeline: every service and platform in one sequence ---------------------------------------------------------
tl = d.get("timeline") or {}
if tl.get("entries"):
    n_all = len(tl["entries"])
    plats = ", ".join(tl.get("platforms") or []) or "the connected sources"
    with st.container(key="card_timeline"):
        st.html(f'<div class="card-h"><span class="t">{icon("timeline")}Unified timeline</span>'
                f'<span class="s">{num(n_all)} entries from {num(len(tl.get("services") or []))} services on {esc(plats)}, '
                f'{esc(hhmm(tl.get("start")))}–{esc(hhmm(tl.get("end")))} UTC · a burst of one signature is one row'
                f'{" · truncated" if tl.get("truncated") else ""}</span></div>')
        lim = None if n_all <= 14 or st.session_state.get(f"tl_all_{cid}") else 14
        markup, has_links = timeline_html(tl, targets, colors, limit=lim)
        if has_links:
            html_with_copy(markup, key=f"tl_{cid}")
        else:
            st.html(markup)
        if n_all > 14:
            st.toggle(f"Show all {n_all} entries", key=f"tl_all_{cid}")

main, side = st.columns([1.9, 1], gap="medium")

with main:
    if g.get("probable_root_cause") and not low:
        show(card(f'<div class="claim" style="grid-template-columns:34px minmax(0,1fr)"><span class="lbl">RC</span>'
                  f'<div class="rootcause">{rich(g["probable_root_cause"], targets)}</div></div>',
                  "Probable root cause", ic="target"))

    reasons = g.get("fix_rationale") or []
    if reasons:
        items = "".join(f'<div class="claim" style="grid-template-columns:34px minmax(0,1fr)"><span class="lbl alt">F{i}</span>'
                        f'<div class="txt">{rich(r, targets, bare=False)}</div></div>' for i, r in enumerate(reasons, 1))
        show(card(items, "Why this fix", ic="lightbulb", sub="each reason cites the evidence behind it"))

    hyps = g.get("hypotheses") or []
    if hyps:
        rows_h = []
        for i, h in enumerate(hyps, 1):
            lk = min(max(float(h.get("likelihood") or 0), 0.0), 1.0)
            ev = cites(h.get("evidence") or [], targets)
            rows_h.append(
                f'<div class="claim"><span class="lbl{" alt" if i > 1 else ""}">H{i}</span>'
                f'<div><div class="txt">{rich(h.get("cause"), targets)}</div>'
                f'{f"<div class=ev><span class=k>Evidence</span>{ev}</div>" if ev else ""}</div>'
                f'<div class="lik">Likelihood <b>{lk:.0%}</b><div class="bar"><i style="width:{lk * 100:.0f}%"></i></div></div></div>')
        show(card("".join(rows_h), "Hypotheses" if not low else "Hypotheses to test", ic="psychology_alt",
                  sub="ranked; chips link to the cited log lines"))

    k8s = d.get("k8s")
    k8s_html = k8s_panel(k8s, targets)
    if k8s_html:
        show(card(k8s_html, "Kubernetes", ic="deployed_code", sub="pods, restarts and OOMKilled around the incident"))
    elif k8s is not None:
        st.html(f'<div class="oneline">{icon("deployed_code")}No Kubernetes fields in these logs.</div>')

with side:
    incs = d.get("incidents") or []
    if incs:
        items = []
        for inc in incs:
            opened = (inc.get("opened_at") or "")[:10]
            mttr = f" · resolved in {float(inc['minutes_to_resolve']):.0f} min" if inc.get("minutes_to_resolve") else ""
            items.append(f'<div class="cm-sig"><span class="nm">{cite_chip(inc.get("id"))} {esc(inc.get("title"))}</span>'
                         f'<span class="val muted" style="font-weight:500;font-size:12px">{float(inc.get("relevance") or 0):.2f}</span>'
                         f'<span class="note">{esc(opened)}{esc(mttr)}<br>{esc((inc.get("resolution") or "")[:180])}</span></div>')
        body = similar_summary(d.get("similar")) + "".join(items)
    else:
        body = '<div class="muted" style="font-size:13px">No similar resolved incident found.</div>'
    show(card(body, "Similar incidents", ic="history", sub="how it was fixed before, and how long it took"))

    kb = d.get("kb") or []
    if kb:
        body = "".join(
            f'<div class="cm-sig"><span class="nm">{cite_chip(k.get("id"))} {esc(k.get("title"))}</span>'
            f'<span class="val muted" style="font-weight:500;font-size:12px">{float(k.get("relevance") or 0):.2f}</span>'
            f'<span class="note">{"Signature match · " if k.get("signature") else ""}{esc(k.get("source") or "local")}</span></div>'
            for k in kb)
    else:
        body = ('<div class="muted" style="font-size:13px">No KB article above the relevance threshold. '
                'Listed as a KB gap in Knowledge.</div>')
    show(card(body, "Knowledge sources", ic="menu_book", sub="relevance"))

    app = d.get("app") or {}
    first = c.get("first_seen_str") or ""
    last = c.get("last_seen_str") or ""
    ctx = [
        ("Client", esc(d.get("client") or "–")),
        ("Application", f'{esc(c.get("service"))}{" · " + esc(app["display_name"]) if app.get("display_name") else ""}'),
        ("Owner team", esc(app.get("owner_team") or "unknown")),
        ("Criticality", f"Tier {app['criticality']}" if app.get("criticality") else "unknown"),
        ("Versions seen", esc(", ".join(c.get("versions_list") or []) or "unknown")),
        ("Last deploy", (f'<span class="vers">{esc(dep.get("previous_version") or "?")} → <b>{esc(dep.get("version"))}</b></span>'
                         f' at {esc(hhmm(dep.get("time")))} UTC · {esc(dep.get("source"))}') if dep else "none seen"),
        ("First · last seen", f'<span class="tnum">{esc(first[11:19])} · {esc(last[11:19])} UTC</span>'),
        ("Events", f'<span class="tnum">{num(c.get("count"))}</span>'),
        ("Exception", f'<span class="mono">{esc(c.get("exception_type") or "n/a")}</span>'),
        ("Read from", " ".join(platform_badge(s.split(":")[0]) + f' <span class="muted mono">{esc(s.split(":", 1)[-1])}</span>'
                               for s in c.get("sources_list") or []) or "–"),
    ]
    show(card('<div class="kv" style="margin-top:0">' + "".join(f'<div class="k">{k}</div><div class="v">{v}</div>'
                                                                  for k, v in ctx) + "</div>", "Context", ic="info"))

    hist = client.optional(f"/clusters/{cid}/handoffs", default=None,
                           refresh="true" if st.session_state.pop("handoff_refresh", False) else None)
    if hist:
        items = []
        for h in hist[:6]:
            tgt = h.get("target")
            lab, ic = HANDOFF.get(tgt, (tgt, "outgoing_mail"))
            ref = esc(h.get("ref") or ("message" if tgt == "teams" else "–"))
            url = h.get("url") if str(h.get("url") or "").startswith(("https://", "http://")) else None
            ref_html = f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{ref}</a>' if url else ref
            t = h.get("ticket") or {}
            extra = " · ".join(x for x in (t.get("assignment_group"), t.get("assigned_to")) if x)
            items.append(f'<div class="irow"><span>{chip("ServiceNow" if tgt == "servicenow" else "Teams", "outline", ic)}</span>'
                         f'<div><div class="t"><b>{ref_html}</b> · {esc(h.get("status") or "")}</div>'
                         f'<div class="m">{esc(h.get("user") or "")} · {esc(hhmm(h.get("ts")))} UTC'
                         f'{" · " + esc(extra) if extra else ""}</div></div><span></span></div>')
        show(card(f'<div class="ilist">{"".join(items)}</div>', "Hand-offs", ic="outgoing_mail",
                  sub="tickets and messages sent for this incident"))
        if any(h.get("target") == "servicenow" for h in hist) and st.button(
                "Refresh ticket status", key=f"ho_refresh_{cid}", type="tertiary", icon=":material/sync:"):
            st.session_state["handoff_refresh"] = True
            st.rerun()

    fb = d.get("feedback") or []
    if fb:
        verbs = {"accept": ("good", "thumb_up", "Accepted"), "reject": ("critical", "thumb_down", "Rejected"),
                 "correct": ("accent", "edit", "Corrected")}
        items = []
        for f in fb[:5]:
            tone, ic, lab = verbs.get(f.get("action"), ("neutral", "chat", f.get("action")))
            extra = f' → {esc(f["category"])}' if f.get("category") else ""
            items.append(f'<div style="display:flex;gap:8px;align-items:center;padding:4px 0;font-size:12.5px">'
                         f'{chip(lab, tone, ic)}<span>{esc(f.get("user"))}{extra}</span></div>')
        show(card("".join(items), "Feedback", ic="forum"))

steps = g.get("resolution_steps") or []
if steps:
    srows = []
    for i, s in enumerate(steps, 1):
        if s.get("type") == "change":
            kind = '<span class="chip" style="background:#1b1a17;border-color:#1b1a17;color:#fff">' \
                   f'{icon("construction")}<span>Change</span></span>'
        else:
            kind = chip("Read-only", "outline", "search")
        src = cites([s.get("source")], targets) if s.get("source") else ""
        srows.append(f'<div class="step"><span class="n">S{i}</span><span>{kind}</span>'
                     f'<span class="a">{rich(s.get("action"), targets)} {src}</span></div>')
    n_change = sum(1 for s in steps if s.get("type") == "change")
    verify = (f'<div class="verify">{icon("task_alt")}<div><b>Verify</b> · {rich(g["verification"], targets)}</div></div>'
              if g.get("verification") else "")
    show(card("".join(srows) + verify, "Resolution steps" if not low else "Suggested diagnostics", ic="checklist",
              sub=f"{len(steps) - n_change} read-only checks · {n_change} change steps · the analyzer runs nothing",
              right=chip("For human execution only", "neutral", "front_hand",
                         title="Advice only: the analyzer has no write access and never runs a step")))
elif g.get("verification"):
    show(card(f'<div class="verify">{icon("task_alt")}<div><b>Verify</b> · {rich(g["verification"], targets)}</div></div>',
              "Verification", ic="task_alt"))

if lines:
    st.html(f'<div class="card-h" style="margin:16px 0 8px 0"><span class="t" style="font-size:15.5px">'
            f'{icon("receipt_long")}Evidence in the log</span><span class="s">labels in the margin name the claim that '
            f'cites the line: RC root cause · H hypothesis · F why this fix · S step · BR service map</span></div>')
    links = d.get("links") or {}
    log_view(lines, refs, colors, links=links, key=f"logv_{cid}")
    if links:
        plats = sorted({v.get("platform") for v in links.values() if v.get("platform")})
        st.caption(f"Each linked line opens the same search in {', '.join(plats)} (or copies the query), so the evidence "
                   "can be checked on the source platform.")
    if not client.can("view_raw"):
        st.caption("Your role sees this template's own lines only; surrounding context lines need an engineer role.")

if low and g.get("handoff_note"):
    st.html(f'<div class="card-h" style="margin:16px 0 8px 0"><span class="t" style="font-size:15.5px">'
            f'{icon("outgoing_mail")}Developer handoff note</span></div>')
    st.code(g["handoff_note"], language=None, wrap_lines=True)


st.caption("Read-only platform: the analyzer never runs these steps. Change steps go through your normal change process. "
           f"Bands: {', '.join(f'{v[2]} ({k})' for k, v in BANDS.items())}.")
