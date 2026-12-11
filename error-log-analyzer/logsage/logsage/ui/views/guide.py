import html

import streamlit as st

from logsage.ui import client
from logsage.ui.components import (PLATFORM_LABEL, SEVERITY_BADGE, band, chips, hhmm, log_view)

meta = st.session_state["meta"]
svc = None if st.session_state.get("service", "All applications") == "All applications" else st.session_state["service"]
rows = client.safe(client.get, "/clusters", service=svc, window=max(st.session_state.get("window", 60), 1440)) or []
options = [r["cluster_id"] for r in rows]
labels = {r["cluster_id"]: f"{r['cluster_id']} · {r['service']} · {r['template'][:60]}" for r in rows}
wanted = st.query_params.get("cluster") or st.session_state.get("cluster")
if wanted and wanted not in options:
    options.insert(0, wanted)
    labels[wanted] = wanted
if not options:
    st.title("Resolution guide")
    st.info("No error templates yet. Open Live triage once logs arrive, or upload a file.", icon=":material/info:")
    st.stop()

top_l, top_r = st.columns([3, 1.2], vertical_alignment="bottom")
cid = top_r.selectbox("Error template", options, index=options.index(wanted) if wanted in options else 0,
                      format_func=lambda c: labels.get(c, c))
st.session_state["cluster"] = cid
st.query_params["cluster"] = cid

with st.spinner("Building the evidence pack and writing the guide…"):
    d = client.safe(client.get, f"/clusters/{cid}")
if d is None:
    st.stop()
c, g = d["cluster"], d["guide"]
with top_l:
    st.caption(f"Live triage › {cid} · {c['service']}")
    heading = (g["summary"] if g else c["template"]).strip()
    if len(heading) > 150:
        heading = heading[:147].rstrip() + "…"
    (st.title if len(heading) <= 60 else st.subheader)(heading, anchor=False)

if g is None:
    st.info("No guide yet. Your role can view guides but not generate them.", icon=":material/info:")
    st.stop()

conf = g.get("confidence") or {}
score = conf.get("score", 0.0)
band_label, band_color = band(conf.get("band"))
low = conf.get("band") == "low"

with st.container(horizontal=True):
    st.badge(d["severity"], icon=":material/priority_high:", color=SEVERITY_BADGE.get(d["severity"], "gray"))
    st.badge(g["category"], icon=":material/category:", color="blue")
    if d["new_since_deploy"]:
        st.badge(f"New since {d['deployment']['version']}", icon=":material/new_releases:", color="violet")
    st.badge(f"Confidence {score:.2f} · {band_label}", icon=":material/verified:", color=band_color)
    st.badge("Written by LLM" if g["generated_by"].startswith("llm") else "Evidence mode (no LLM)",
             icon=":material/psychology:", color="gray")

if d.get("injection"):
    st.error("**Prompt-injection attempt in these log lines.** "
             f"Patterns: {', '.join(d['injection'].get('patterns', []))}. The text was passed to the reasoner as "
             "untrusted data and no instruction in it was followed.", icon=":material/gpp_maybe:")

with st.container(horizontal=True):
    if client.can("feedback"):
        if st.button("Accept", type="secondary" if low else "primary", icon=":material/thumb_up:"):
            out = client.safe(client.post, f"/clusters/{cid}/feedback", {"action": "accept"})
            if out:
                st.toast("Accepted. A KB draft was created for review." if out.get("draft") else "Accepted.",
                         icon=":material/check:")
        with st.popover("Correct", icon=":material/edit:"):
            cat = st.selectbox("Right category", meta["categories"],
                               index=meta["categories"].index(g["category"]) if g["category"] in meta["categories"] else 0)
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
        st.code(g.get("handoff_note") or f"{g['summary']}\nTemplate {cid}", language=None, wrap_lines=True)

main, side = st.columns([2, 1], gap="large")

with main:
    if low:
        st.error(f"**Low confidence ({score:.2f}): hypotheses only.** Escalate to "
                 f"{g.get('escalate_to') or 'the owning team'} with the handoff note. Diagnostic steps are safe to run; "
                 "no change steps are suggested until the cause is confirmed.", icon=":material/report:")
    elif g.get("probable_root_cause"):
        with st.container(border=True):
            st.markdown("#### :material/target: Probable root cause")
            st.markdown(g["probable_root_cause"])

    corr = d["correlation"]
    if corr["hops"]:
        with st.container(border=True):
            st.markdown("#### :material/hub: Blast radius")
            st.caption(f"Followed {corr['traces']} shared trace id(s) across "
                       f"{', '.join(PLATFORM_LABEL.get(p, p) for p in corr['platforms'])}. "
                       "Services are ordered by where errors appear first in each request.")
            parts = []
            for i, h in enumerate(corr["hops"]):
                if i:
                    parts.append('<span class="hop-arrow">→</span>')
                origin = h["service"] == corr["origin"]
                parts.append(
                    f'<div class="hop{" origin" if origin else ""}"><div class="svc">{html.escape(h["service"])}'
                    f'{" · likely origin" if origin else ""}</div><div class="meta">{h["errors"]} errors · first '
                    f'{h["first_error"]} · {PLATFORM_LABEL.get(h["source_type"], h["source_type"])}</div>'
                    f'<div class="meta">{html.escape(h.get("top_cluster") or "")}</div></div>')
            st.html(f'<div class="hop-row">{"".join(parts)}</div>')

    st.markdown("#### Hypotheses")
    for i, h in enumerate(g["hypotheses"], 1):
        with st.container(border=True):
            c1, c2 = st.columns([3, 1], vertical_alignment="center")
            c1.markdown(f"**H{i}.** {h['cause']}")
            c1.html(chips(h["evidence"]))
            c2.progress(min(max(h["likelihood"], 0.0), 1.0), text=f"Likelihood {h['likelihood']:.0%}")

    if d["lines"]:
        st.markdown("#### Evidence in the log")
        log_view(d["lines"])
        st.caption("Orange lines are cited by the guide; blue lines belong to this template; the rest are "
                   "neighbouring lines (±5 min) from the same application. All text is masked.")

    steps = g.get("resolution_steps", [])
    if steps:
        st.markdown("#### Resolution steps" if not low else "#### Suggested diagnostics")
        for i, s in enumerate(steps, 1):
            css, label = ("step-diag", "Diagnostic") if s["type"] == "diagnostic" else ("step-change", "Change")
            st.html(f'<div class="step"><b>{i}.</b> <span class="step-type {css}">{label}</span>'
                    f'{html.escape(s["action"])} {chips([s.get("source")])}</div>')
        st.caption("Read-only platform: the analyzer never runs these steps. Change steps need your normal change process.")
    if g.get("verification"):
        st.markdown(f":material/task_alt: **Verify:** {g['verification']}")
    if low and g.get("handoff_note"):
        st.markdown("#### Developer handoff note")
        st.code(g["handoff_note"], language=None, wrap_lines=True)

with side:
    with st.container(border=True):
        st.markdown("#### Confidence")
        s1, s2 = st.columns([1, 1], vertical_alignment="center")
        s1.metric("Score", f"{score:.2f}", label_visibility="collapsed")
        s2.badge(band_label, color=band_color)
        sig = conf.get("signals", {})
        notes = sig.get("notes", {})
        for key in ("retrieval", "classifier", "consistency", "evidence"):
            value = float(sig.get(key, 0) or 0)
            flag = " · weakest" if key == conf.get("weakest") else ""
            st.progress(min(value, 1.0), text=f"**{key.title()}** {value:.2f}{flag}")
            if notes.get(key):
                st.caption(notes[key])
        st.caption("C = 0.30·retrieval + 0.25·classifier + 0.25·consistency + 0.20·evidence. "
                   "High ≥ 0.75, medium ≥ 0.50.")

    with st.container(border=True):
        st.markdown("#### Similar incidents")
        if d["incidents"]:
            for inc in d["incidents"]:
                opened = (inc.get("opened_at") or "")[:10]
                mttr = f" · resolved in {inc['minutes_to_resolve']:.0f} min" if inc.get("minutes_to_resolve") else ""
                st.markdown(f"**{inc['id']}** · {opened} · relevance {inc['relevance']:.2f}  \n{inc['title']}  \n"
                            f":gray[{(inc.get('resolution') or '')[:160]}{mttr}]")
        else:
            st.markdown(":gray[No similar resolved incident found.]")

    with st.container(border=True):
        st.markdown("#### Sources")
        if d["kb"]:
            for k in d["kb"]:
                sig_txt = " · signature match" if k.get("signature") else ""
                st.markdown(f":material/article: **{k['id']}** {k['title']}  \n:gray[relevance {k['relevance']:.2f}"
                            f"{sig_txt} · {k.get('source') or 'local'}]")
        else:
            st.markdown(":gray[No KB article above the relevance threshold. Listed as a KB gap.]")

    with st.container(border=True):
        st.markdown("#### Context")
        app = d.get("app") or {}
        dep = d.get("deployment") or {}
        ctx = {
            "Application": f"{c['service']} · {app.get('display_name') or ''}".strip(" ·"),
            "Owner team": app.get("owner_team") or "unknown",
            "Criticality": f"Tier {app['criticality']}" if app.get("criticality") else "unknown",
            "Versions seen": ", ".join(c.get("versions_list", [])) or "unknown",
            "Last deploy": f"{dep['version']} at {hhmm(dep['time'])} UTC ({dep.get('source')})" if dep else "none seen",
            "First / last seen": f"{c['first_seen_str'][11:19]} / {c['last_seen_str'][11:19]} UTC",
            "Events": f"{c['count']:,}",
            "Exception": c.get("exception_type") or "n/a",
            "Read from": ", ".join(c.get("sources_list", [])),
        }
        for k, v in ctx.items():
            st.markdown(f":gray[{k}]  \n{v}")
