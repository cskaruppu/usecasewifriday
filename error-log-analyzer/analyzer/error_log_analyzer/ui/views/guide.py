import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (BANDS, band_chip, blast_radius, card, chip, cite_chip, cited_ids, cites,
                                              confidence_meter, empty_state, esc, hhmm, icon, impact_panel, log_view,
                                              notice, num, page_header, platform_badge, rich, service_colors,
                                              severity_explainer, sev_chip, show, trend_chip)

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
svc = None if st.session_state.get("service", "All applications") == "All applications" else st.session_state["service"]
rows = client.safe(client.get, "/clusters", service=svc, window=max(st.session_state.get("window", 60), 1440)) or []
options = [r["cluster_id"] for r in rows]
labels = {r["cluster_id"]: f"{r['cluster_id']} · {r['service']} · {r['template'][:56]}" for r in rows}
wanted = st.query_params.get("cluster") or st.session_state.get("cluster")
if wanted and wanted not in options:
    options.insert(0, wanted)
    labels[wanted] = wanted
if not options:
    page_header("Resolution guide", "A cited, confidence-scored guide for one error template.")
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
    page_header(heading, crumbs=["Operate", "Live triage", f"{cid} · {c.get('service', '')}"])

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
if d.get("new_since_deploy") and dep:
    chip_row.append(chip(f"New since {dep.get('version')}", "accent", "new_releases"))
impact = d.get("impact") or {}
if impact.get("trend"):
    chip_row.append(trend_chip(impact["trend"]))
chip_row.append(chip("Written by LLM" if gen.startswith("llm") else "Evidence mode · no LLM", "neutral", "psychology",
                     title=gen))
st.html(f'<div class="chips" style="margin:2px 0 12px 0">{"".join(chip_row)}</div>')

if d.get("injection"):
    pats = ", ".join((d["injection"] or {}).get("patterns", []))
    notice("critical", "gpp_maybe", f"<b>Prompt-injection attempt in these log lines.</b> Patterns: {esc(pats)}. The text "
           "was passed to the reasoner as untrusted data and no instruction in it was followed.")

with st.container(horizontal=True, key="guide_actions"):
    if client.can("feedback"):
        if st.button("Accept", type="secondary" if low else "primary", icon=":material/thumb_up:"):
            out = client.safe(client.post, f"/clusters/{cid}/feedback", {"action": "accept"})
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
st.html(f'<div style="display:grid;grid-template-columns:repeat({len(strip)},minmax(0,1fr));gap:14px;'
        f'align-items:stretch;margin:6px 0 2px 0" class="strip">{"".join(strip)}</div>'
        '<style>.strip > .card {height: 100%; box-sizing: border-box;}</style>')

main, side = st.columns([1.9, 1], gap="medium")

with main:
    if g.get("probable_root_cause") and not low:
        show(card(f'<div class="claim" style="grid-template-columns:34px minmax(0,1fr)"><span class="lbl">RC</span>'
                  f'<div class="rootcause">{rich(g["probable_root_cause"], targets)}</div></div>',
                  "Probable root cause", ic="target"))

    path = blast_radius(d.get("correlation"), colors, targets)
    if path:
        corr = d.get("correlation") or {}
        method = corr.get("method")
        tag = ""
        if method == "time+dependency":
            tag = chip("Probable, not proven", "warning", "help", title="No shared trace ids; linked by timing and the CMDB")
        elif method in ("trace", "trace+time"):
            tag = chip(f"{num(corr.get('traces'))} shared traces", "outline", "link")
        show(card(path, "Blast radius", ic="hub", sub="origin → affected services, first error per hop", right=tag))

    reasons = g.get("fix_rationale") or []
    if reasons:
        items = "".join(f'<li><span><span class="ref" style="margin-right:6px">F{i}</span>'
                        f'{rich(r, targets, bare=False)}</span></li>' for i, r in enumerate(reasons, 1))
        show(card(f'<ol class="reasons">{items}</ol>', "Why this fix", ic="lightbulb",
                  sub="each reason cites the evidence behind it"))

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

    steps = g.get("resolution_steps") or []
    if steps:
        srows = []
        for i, s in enumerate(steps, 1):
            if s.get("type") == "change":
                kind = '<span class="chip" style="background:#1b1a17;border-color:#1b1a17;color:#fff">' \
                       f'{icon("construction")}<span>Change</span></span>'
            else:
                kind = chip("Read-only check", "outline", "search")
            src = cites([s.get("source")], targets) if s.get("source") else ""
            srows.append(f'<div class="step"><span class="n">S{i}</span><span>{kind}</span>'
                         f'<span class="a">{rich(s.get("action"), targets)} {src}</span></div>')
        n_change = sum(1 for s in steps if s.get("type") == "change")
        verify = (f'<div class="verify">{icon("task_alt")}<div><b>Verify</b> · {rich(g["verification"], targets)}</div></div>'
                  if g.get("verification") else "")
        show(card("".join(srows) + verify, "Resolution steps" if not low else "Suggested diagnostics", ic="checklist",
                  sub=f"{len(steps) - n_change} read-only checks · {n_change} change steps",
                  right=chip("Advice only · nothing is executed", "neutral", "visibility")))
    elif g.get("verification"):
        show(card(f'<div class="verify">{icon("task_alt")}<div><b>Verify</b> · {rich(g["verification"], targets)}</div></div>',
                  "Verification", ic="task_alt"))

    if lines:
        st.html(f'<div class="card-h" style="margin:16px 0 8px 0"><span class="t" style="font-size:15.5px">'
                f'{icon("receipt_long")}Evidence in the log</span><span class="s">labels in the margin name the claim that '
                f'cites the line: RC root cause · H hypothesis · F why this fix · S step · BR blast radius</span></div>')
        log_view(lines, refs, colors)
        if not client.can("view_raw"):
            st.caption("Your role sees this template's own lines only; surrounding context lines need an engineer role.")

    if low and g.get("handoff_note"):
        st.html(f'<div class="card-h" style="margin:16px 0 8px 0"><span class="t" style="font-size:15.5px">'
                f'{icon("outgoing_mail")}Developer handoff note</span></div>')
        st.code(g["handoff_note"], language=None, wrap_lines=True)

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
        body = "".join(items)
    else:
        body = '<div class="muted" style="font-size:13px">No similar resolved incident found.</div>'
    show(card(body, "Similar incidents", ic="history", sub="relevance"))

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

st.caption("Read-only platform: the analyzer never runs these steps. Change steps go through your normal change process. "
           f"Bands: {', '.join(f'{v[2]} ({k})' for k, v in BANDS.items())}.")
