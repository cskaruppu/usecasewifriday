import html

import streamlit as st

import mock_data as md
from components import SEVERITY_BADGE, band, sample_data_note

options = list(md.GUIDES)
wanted = st.query_params.get("cluster") or st.session_state.get("cluster") or options[0]
if wanted not in md.GUIDES:
    st.info(f"The mockup only has full guides for {', '.join(options)}. Showing {options[0]}.",
            icon=":material/info:")
    wanted = options[0]

top_l, top_r = st.columns([3, 1], vertical_alignment="bottom")
with top_r:
    cid = st.selectbox("Cluster", options, index=options.index(wanted))
g = md.GUIDES[cid]
weights = {"Retrieval": 0.30, "Classifier": 0.25, "Consistency": 0.25, "Evidence": 0.20}
score = round(sum(weights[k] * v for k, v in g["signals"].items()), 2)
band_label, band_color = band(score)

with top_l:
    st.caption(f"Live triage › {cid}")
    st.title(g["summary"])

with st.container(horizontal=True):
    st.badge(g["severity"], icon=":material/priority_high:", color=SEVERITY_BADGE[g["severity"]])
    st.badge(g["category"], icon=":material/category:", color="blue")
    if g["new"]:
        st.badge(f"New since {md.RELEASE}", icon=":material/new_releases:", color="violet")
    st.badge(f"Confidence {score:.2f} · {band_label}", icon=":material/verified:", color=band_color)

with st.container(horizontal=True):
    low = score < 0.5
    if st.button("Accept", type="secondary" if low else "primary", icon=":material/thumb_up:"):
        st.toast("Accepted. A draft KB article was created from this guide.", icon=":material/check:")
    with st.popover("Correct", icon=":material/edit:"):
        st.text_area("What was the actual cause or fix?")
        st.button("Submit correction")
    if st.button("Escalated" if low else "Escalate", icon=":material/escalator_warning:", disabled=low):
        st.toast(f"Escalated to {g['context']['Owner team']}.", icon=":material/send:")
    with st.popover("Developer handoff", icon=":material/content_copy:"):
        st.code(g.get("handoff", f"[LogSage] {g['summary']}\nCluster {cid} · {g['context']['Version']}"),
                language=None)

main, side = st.columns([2, 1], gap="large")

with main:
    if g["root_cause"]:
        with st.container(border=True):
            st.markdown("#### :material/target: Probable root cause")
            st.markdown(g["root_cause"])
    else:
        st.error(
            f"**Low confidence ({score:.2f}): hypotheses only.** Escalated to {g['context']['Owner team']} "
            "with a developer handoff note. No guide steps are shown until the cause is confirmed.",
            icon=":material/report:",
        )

    st.markdown("#### Hypotheses")
    for i, h in enumerate(g["hypotheses"], 1):
        with st.container(border=True):
            c1, c2 = st.columns([3, 1], vertical_alignment="center")
            c1.markdown(f"**H{i}.** {h['cause']}")
            c1.html("".join(f'<span class="chip">{html.escape(e)}</span>' for e in h["evidence"]))
            c2.progress(h["likelihood"], text=f"Likelihood {h['likelihood']:.0%}")

    st.markdown("#### Evidence in the log")
    rows = "".join(
        f'<div class="log-row{" hit" if hit else ""}"><span class="log-ln">{n}</span>'
        f"<span>{ts}</span><span class=\"lvl-{lvl}\">{lvl}</span><span>{svc}</span>"
        f"<span>{html.escape(msg)}</span></div>"
        for n, ts, lvl, svc, msg, hit in g["log_lines"]
    )
    st.html(f'<div class="log-view">{rows}</div>')
    st.caption("Highlighted lines are cited by the hypotheses. Neighbouring lines come from get_neighbor_logs (±5 min).")

    if g["steps"]:
        st.markdown("#### Resolution steps" if g["root_cause"] else "#### Suggested diagnostics")
        for i, (kind, action, source) in enumerate(g["steps"], 1):
            css = "step-diag" if kind == "Diagnostic" else "step-change"
            st.html(
                f'<div style="padding:6px 0;border-bottom:1px solid #eee"><b>{i}.</b> '
                f'<span class="step-type {css}">{kind}</span>{html.escape(action).replace("`", "")} '
                f'<span class="chip">{source}</span></div>'
            )
    if g["verification"]:
        st.markdown(f":material/task_alt: **Verify:** {g['verification']}")

    if g.get("handoff"):
        st.markdown("#### Developer handoff note")
        st.caption("Ready to paste into the ticket. Use the copy icon at the top right of the box.")
        st.code(g["handoff"], language=None, wrap_lines=True)

with side:
    with st.container(border=True):
        st.markdown("#### Confidence")
        s1, s2 = st.columns([1, 1], vertical_alignment="center")
        s1.metric("Score", f"{score:.2f}", label_visibility="collapsed")
        s2.badge(band_label, color=band_color)
        weakest = min(g["signals"], key=g["signals"].get)
        for name, value in g["signals"].items():
            flag = " · weakest" if name == weakest else ""
            st.progress(value, text=f"**{name}** {value:.2f}{flag}")
            st.caption(g["signal_notes"][name])
        st.caption("C = 0.30·retrieval + 0.25·classifier + 0.25·consistency + 0.20·evidence")

    with st.container(border=True):
        st.markdown("#### Similar incidents")
        if g["similar"]:
            for inc, date, title, outcome, sim in g["similar"]:
                st.markdown(f"**{inc}** · {date}  \n{title}  \n:gray[{outcome} · similarity {sim:.2f}]")
        else:
            st.markdown(":gray[No similar resolved incident found.]")

    with st.container(border=True):
        st.markdown("#### Sources")
        if g["sources"]:
            for sid, title in g["sources"]:
                st.markdown(f":material/article: **{sid}** {title}")
        else:
            st.markdown(":gray[No KB article above the relevance threshold. Added to the KB gap list.]")

    with st.container(border=True):
        st.markdown("#### Context")
        for k, v in g["context"].items():
            st.markdown(f":gray[{k}]  \n{v}")

sample_data_note()
