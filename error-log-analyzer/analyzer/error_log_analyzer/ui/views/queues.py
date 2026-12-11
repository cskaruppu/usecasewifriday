from collections import Counter

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    QUEUE,
    TONES,
    band_chip,
    empty_state,
    esc,
    icon,
    novelty_tag,
    num,
    page_header,
    sev_chip,
    sla_chip,
    table,
)

persona = st.session_state.get("persona")
sme_view = persona == "sme"
ORDER = ["act", "review", "sme", "pending"]
INTRO = {
    "act": "High confidence: the guide is backed by matching knowledge and evidence. The on-call engineer can act on it.",
    "review": "Medium confidence: an L2/L3 engineer verifies the cause with the read-only checks before any change.",
    "sme": "Low confidence: the evidence does not settle the cause. The subject-matter expert for the application decides.",
    "pending": "The guide is still being written; the incident is routed once its confidence is known.",
}

if sme_view:
    page_header("SME queue", "Low-confidence incidents routed to subject-matter experts: the evidence does not settle the "
                             "cause, so an expert decides. Oldest and most severe first.")
else:
    page_header("Queues", "Every incident is routed by the confidence of its guide: act now, L2/L3 review or the SME queue.")

data = client.optional("/ops/queues", window=max(st.session_state.get("window", 60), 1440))
if not data:
    empty_state("move_to_inbox", "Queues are not available yet", "They appear as soon as the API serves /ops/queues.")
    st.stop()
queues = {q: [r for r in data.get(q) or [] if client.in_tenant(r)] for q in ORDER}

tiles = []
for q in ORDER:
    tone, ic, lab = QUEUE[q]
    bg, bd, ink = TONES[tone]
    n = len(queues[q])
    mine = sme_view and q == "sme"
    tiles.append(f'<div class="stile{" zero" if not n else ""}" style="background:{bg};border-color:{bd}'
                 f'{";box-shadow:0 0 0 2px " + ink if mine else ""}"><div class="l" style="color:{ink}">{icon(ic)}{lab}</div>'
                 f'<div class="v">{num(n)}</div><div class="c">incident{"s" if n != 1 else ""}</div></div>')
st.html(f'<div class="stiles" style="grid-template-columns:repeat(4,minmax(0,1fr));margin:4px 0 14px 0">{"".join(tiles)}</div>')

SEV_RANK = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}


def render(q: str) -> None:
    rows = sorted(queues[q], key=lambda r: (SEV_RANK.get(r.get("severity"), 4), r.get("first_seen") or ""))
    st.caption(INTRO[q] + " The reason is shown where it differs for an incident.")
    if not rows:
        empty_state(QUEUE[q][1], "Nothing in this queue", "Incidents appear here as soon as their guide is routed.")
        return
    common = Counter((r.get("routing") or {}).get("why") for r in rows).most_common(1)[0][0]
    cols = [("Severity", "nowrap"), ("Incident", ""), ("Client", "nowrap"), ("Events", "num"), ("Who acts", "wide"),
            ("SLA", "nowrap"), ("Confidence", "nowrap")]
    out = []
    for r in rows:
        rt, sl = r.get("routing") or {}, r.get("sla") or {}
        out.append({
            "id": r["cluster_id"], "Severity": sev_chip(r.get("severity")),
            "Incident": f'<div class="tpl">{esc(r.get("template"))}{novelty_tag(r)}</div><div class="tpl-meta">'
                        f'<span class="mono">{esc(r["cluster_id"])}</span><span>{esc(r.get("service"))}</span>'
                        f'<span>{esc(r.get("category") or "")}</span></div>',
            "Client": esc(r.get("client") or "–"), "Events": num(r.get("window_count")),
            "Who acts": f'<div style="font-weight:550">{esc(rt.get("who") or "–")}</div>'
                        + (f'<div class="muted" style="font-size:11.5px;margin-top:2px">{esc(rt["why"])}</div>'
                           if rt.get("why") and (rt["why"] != common or len(rows) == 1) else ""),
            "SLA": (f'<span title="{esc(sl.get("summary") or "")}">{sla_chip(sl.get("status"))}</span>'
                    if sl.get("status") else '<span class="muted">quiet</span>'),
            "Confidence": band_chip(r.get("band"), r.get("confidence"), short=True) if r.get("confidence") is not None
            else band_chip(r.get("band"), short=True),
        })
    clicked = table(cols, out, key=f"q_{q}", row_id="id",
                    caption="Select a row to open it in the incident workspace · hover the SLA chip for the prediction")
    if clicked:
        st.session_state["cluster"] = clicked
        st.switch_page("views/guide.py")


if sme_view:
    render("sme")
    others = sum(len(queues[q]) for q in ("act", "review", "pending"))
    if others and st.toggle(f"Show the other queues ({others} incidents)", key="q_show_all"):
        for q in ("review", "act", "pending"):
            st.html(f'<div class="card-h" style="margin:16px 0 4px 0"><span class="t">{icon(QUEUE[q][1])}'
                    f'{esc(QUEUE[q][2])}</span></div>')
            render(q)
else:
    tabs = st.tabs([f"{QUEUE[q][2]} · {len(queues[q])}" for q in ORDER])
    for tab, q in zip(tabs, ORDER, strict=True):
        with tab:
            render(q)
