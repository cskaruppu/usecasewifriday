import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    DIM_LABEL,
    SERIES,
    aging_list,
    card,
    chip,
    compact,
    empty_state,
    esc,
    fmt_minutes,
    heatmap_html,
    icon,
    kpis,
    novelty_tag,
    num,
    page_header,
    section_title,
    sev_chip,
    show,
    sla_tiles,
    stacked_time_bars,
    table,
)

window = st.session_state.get("window", 60)
win_txt = f"{window // 60} h" if window >= 60 and window % 60 == 0 else f"{window} min"
BUCKETS = {15: 15, 60: 12, 180: 12, 720: 12, 1440: 24}
buckets = BUCKETS.get(window, 12)

head_l, head_r = st.columns([3, 1.3], vertical_alignment="bottom")
with head_l:
    page_header("Operations overview", f"Where errors are now, what is new, and what may breach its target. Last {win_txt}, "
                                       "every application in your scope.")
dims = ["client", "service", "env", "cloud"]
dim = head_r.segmented_control("Group the heatmap by", dims, default="client", key="ov_dim",
                               format_func=lambda d: DIM_LABEL.get(d, d)) or "client"

ov = client.optional("/ops/overview", window=window, buckets=buckets, dim=dim)
if not ov:
    empty_state("dashboard", "The operations overview is not available yet",
                "It appears as soon as the API serves /ops/overview. Live triage has the same incidents meanwhile.")
    st.stop()

k = ov.get("kpis") or {}
errs, prev = k.get("errors") or 0, k.get("errors_prev") or 0
if prev and 0.2 <= errs / prev <= 5:
    ch = (errs - prev) / prev
    delta = f'{"↑" if ch > 0 else "↓"} {abs(ch):.0%} vs the previous {win_txt}'
else:
    delta = f'{"↑" if errs > prev else "↓" if errs < prev else ""} from {compact(prev)} in the previous {win_txt}'.strip()
sla = ov.get("sla") or {}
kpis([
    {"label": "Error events", "icon": "error", "value": compact(errs), "context": delta,
     "help": "ERROR and FATAL events in the window"},
    {"label": "Active signatures", "icon": "category", "value": num(k.get("active")),
     "context": f'across {num(k.get("clients"))} client{"s" if k.get("clients") != 1 else ""}'},
    {"label": "Never seen before", "icon": "fiber_new", "value": num(k.get("new")), "attn": bool(k.get("new")),
     "context": "no known-error match"},
    {"label": "P1 · P2 open", "icon": "priority_high", "value": f'{num(k.get("p1"))} · {num(k.get("p2"))}',
     "context": "critical · high"},
    {"label": "Likely to breach", "icon": "alarm", "value": num(sla.get("likely_breach")),
     "attn": bool(sla.get("likely_breach")), "context": f'{num(sla.get("at_risk"))} more at risk'},
])

# -- heatmap -------------------------------------------------------------------------------------------------------------
hm = ov.get("heatmap") or {}
bucket_list = ov.get("buckets") or []
width = (ov.get("window_minutes") or window) / max(len(bucket_list), 1)
if hm.get("rows"):
    show(card(heatmap_html(hm, bucket_list, width), f"Error heatmap by {DIM_LABEL.get(dim, dim).lower()}", ic="grid_on",
              sub=f"ERROR+ events per {fmt_minutes(width)}, last {win_txt}, UTC"))
else:
    show(card('<div class="muted" style="font-size:13px">No ERROR or FATAL events in this window.</div>',
              f"Error heatmap by {DIM_LABEL.get(dim, dim).lower()}", ic="grid_on"))

left, right = st.columns([1.35, 1], gap="medium")

# -- new vs known ---------------------------------------------------------------------------------------------------------
with left, st.container(key="card_newknown"):
    nvk = ov.get("new_vs_known") or {}
    new, known = nvk.get("new") or [], nvk.get("known") or []
    t_new, t_known = sum(new), sum(known)
    share = f"{t_new / (t_new + t_known):.0%} new" if (t_new + t_known) else ""
    st.html(f'<div class="card-h"><span class="t">{icon("fiber_new")}New vs known errors</span>'
            f'<span class="s">WARN+ events per {esc(fmt_minutes(width))}; new = signature first seen in the last 24 h</span>'
            f'<span class="r">{chip(share, "accent", "fiber_new") if share else ""}</span></div>')
    if bucket_list and (t_new or t_known):
        rows = []
        for i, b in enumerate(bucket_list):
            rows.append({"time": pd.Timestamp(b), "kind": "New", "errors": new[i] if i < len(new) else 0, "rank": 0})
            rows.append({"time": pd.Timestamp(b), "kind": "Known", "errors": known[i] if i < len(known) else 0, "rank": 1})
        df = pd.DataFrame(rows)
        st.altair_chart(stacked_time_bars(df, ["New", "Known"], SERIES[:2], height=230, bar_minutes=width),
                        width="stretch")
        if not t_known:
            st.caption("Every signature in this window is new: the data starts inside the last 24 hours.")
    else:
        empty_state("bar_chart", "No WARN or ERROR events in this window")

with left:
    hs = ov.get("high_severity") or []
    if hs:
        items = "".join(f'<div class="irow"><span>{sev_chip(h.get("severity"))}</span><div><div class="t">'
                        f'<span class="mono">{esc(h.get("cluster_id"))}</span> · {esc(h.get("service"))}'
                        f'{" · " + esc(h["client"]) if h.get("client") else ""}</div>'
                        f'<div class="m">{esc((h.get("template") or "")[:140])}</div></div>'
                        f'<div class="r"><span class="age">{num(h.get("count"))}</span>'
                        f'<span class="muted" style="font-size:11px">events</span></div></div>' for h in hs)
        show(card(f'<div class="ilist">{items}</div>', "P1 and P2 in the window", ic="priority_high",
                  sub="the incidents a shift lead is asked about first"))

# -- SLA risk ---------------------------------------------------------------------------------------------------------------
with right, st.container(key="card_sla"):
    st.html(f'<div class="card-h"><span class="t">{icon("timer")}SLA risk</span>'
            f'<span class="s">open incidents against the resolution target for their severity</span></div>')
    st.html(sla_tiles(sla))
    aging = sla.get("aging") or []
    if aging:
        st.html('<div class="eyebrow" style="margin:14px 0 4px 0">Oldest open incidents</div>' + aging_list(aging[:6]))
    else:
        st.caption("No open incidents with an SLA target.")

# -- top recurring signatures --------------------------------------------------------------------------------------------------
top = ov.get("top_signatures") or []
section_title("Top recurring signatures", "most events in the window; select a row to open it in the incident workspace",
              ic="repeat")
if top:
    cols = [("Severity", "nowrap"), ("Signature", ""), ("Client", "nowrap"), ("Events", "num"), ("All time", "num"),
            ("Days seen", "num"), ("Category", "wrap")]
    out = [{"id": t["cluster_id"], "Severity": sev_chip(t.get("severity")),
            "Signature": f'<div class="tpl">{esc(t.get("template"))}{novelty_tag(t)}</div><div class="tpl-meta">'
                         f'<span class="mono">{esc(t["cluster_id"])}</span><span>{esc(t.get("service"))}</span></div>',
            "Client": esc(t.get("client") or "–"), "Events": num(t.get("window_count")), "All time": num(t.get("count")),
            "Days seen": num(t.get("days_seen")), "Category": esc(t.get("category") or "Unclassified")} for t in top]
    clicked = table(cols, out, key="ov_top", row_id="id",
                    caption="Events = in this window · All time = since first seen · Days seen = distinct days with events")
    if clicked:
        st.session_state["cluster"] = clicked
        st.switch_page("views/guide.py")
else:
    empty_state("inbox", "No signatures in this window")
