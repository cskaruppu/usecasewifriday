import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    BANDS,
    band_chip,
    bar_chart,
    calibration_chart,
    chip,
    cite_chip,
    empty_state,
    esc,
    fmt_minutes,
    grouped_hbars,
    icon,
    kpis,
    notice,
    num,
    page_header,
    pct_lines,
    section_title,
    service_colors,
    svc_label,
    table,
)

meta = st.session_state["meta"]
colors = service_colors(meta["services"])
page_header("Insights", "Computed from this installation's own activity. Nothing here is estimated or invented: "
                        "an empty panel means there is no data yet.")

ins = client.safe(client.get, "/insights")
if ins is None:
    st.stop()
fb, fn = ins.get("feedback") or {}, ins.get("funnel") or {}

kpis([
    {"label": "Guides rated", "icon": "rate_review", "value": num(fb.get("rated")), "context": "accept · correct · reject"},
    {"label": "Acceptance rate", "icon": "thumb_up",
     "value": f"{fb['acceptance_rate']:.0%}" if fb.get("acceptance_rate") is not None else "–",
     "context": "accepted of all rated", "help": "Accepted / (accepted + corrected + rejected)"},
    {"label": "Time to accepted guide", "icon": "timer",
     "value": f"{ins['mttd_minutes']:.1f}" if ins.get("mttd_minutes") else "–", "unit": "min" if ins.get("mttd_minutes") else None,
     "context": "first event → accepted guide (live mode)",
     "help": "From the template's first event to an engineer accepting its guide (live mode only)"},
    {"label": "Average confidence", "icon": "verified",
     "value": f"{ins['avg_confidence']:.2f}" if ins.get("avg_confidence") else "–", "context": "across all guides"},
    {"label": "Learned corrections", "icon": "school", "value": num(ins.get("learned_labels")),
     "context": "learned without retraining", "help": "Category corrections the classifier learned without retraining"},
])

# -- time to diagnosis, with and without the guide ---------------------------------------------------------------------------------
dt = ins.get("diagnosis_time")
acc = ins.get("accuracy_over_time")
if dt is not None or acc is not None:
    d1, d2 = st.columns(2, gap="medium")
    with d1, st.container(key="card_diag"):
        st.html(f'<div class="card-h"><span class="t">{icon("timer")}Time to diagnosis</span>'
                f'<span class="s">median, with the guide and without it</span></div>')
        w, wo = (dt or {}).get("with_ai") or {}, (dt or {}).get("without_ai") or {}

        def fig(x: dict, label: str, tone: str) -> str:
            val = fmt_minutes(x["median_minutes"]) if x.get("median_minutes") is not None else "–"
            return (f'<div style="flex:1;min-width:0"><div class="eyebrow">{label}</div><div class="fv" style="font-size:26px;'
                    f'font-weight:650;color:{tone};letter-spacing:-.02em;margin-top:2px">{esc(val)}</div>'
                    f'<div class="muted" style="font-size:11.5px;line-height:1.45;margin-top:2px">{esc(x.get("basis") or "")}'
                    f'{" · n = " + num(x.get("n")) if x.get("n") else ""}</div></div>')
        st.html(f'<div style="display:flex;gap:18px;margin-bottom:6px">{fig(w, "With the guide", "var(--ink)")}'
                f'{fig(wo, "Without it", "var(--ink-2)")}</div>')
        bc = [r for r in (dt or {}).get("by_category") or [] if r.get("with_ai") is not None or r.get("without_ai") is not None]
        if bc:
            rows = []
            for r in bc:
                for key, lab in (("with_ai", "With the guide"), ("without_ai", "Without it")):
                    if r.get(key) is not None:
                        rows.append({"Category": r.get("category") or "Unclassified", "Measure": lab,
                                     "Minutes": float(r[key])})
            st.altair_chart(grouped_hbars(pd.DataFrame(rows), "Category", "Measure", "Minutes",
                                          ["With the guide", "Without it"], "Median minutes"), width="stretch")
        st.caption("Without it = engineers' own estimate when they accept a guide (asked in the Accept form), or past "
                   "incidents' open-to-resolved time when nobody has answered yet.")
    with d2, st.container(key="card_acc"):
        st.html(f'<div class="card-h"><span class="t">{icon("trending_up")}Guide accuracy over time</span>'
                f'<span class="s">per day, from Accept · Correct · Reject</span></div>')
        if acc:
            rows = []
            for r in acc:
                for key, lab in (("accuracy", "Accuracy (not corrected)"), ("acceptance", "Accepted as written")):
                    if r.get(key) is not None:
                        rows.append({"day": pd.Timestamp(r["day"]), "measure": lab, "rate": float(r[key]),
                                     "rated": r.get("rated") or 0})
            st.altair_chart(pct_lines(pd.DataFrame(rows), ["Accuracy (not corrected)", "Accepted as written"]),
                            width="stretch")
            last = acc[-1]
            st.caption(f'Latest day: {num(last.get("rated"))} rated · {num(last.get("accepted"))} accepted · '
                       f'{num(last.get("corrected"))} corrected · {num(last.get("rejected"))} rejected. '
                       "Accuracy = 1 − corrected / rated.")
        else:
            empty_state("rate_review", "No ratings yet", "Accept, correct or reject a few guides to see the trend.")

c1, c2 = st.columns(2, gap="medium")
with c1, st.container(key="card_funnel"):
    st.html(f'<div class="card-h"><span class="t">{icon("filter_alt")}Cost funnel</span>'
            f'<span class="s">how much of the log volume reaches each stage</span></div>')
    stages = pd.DataFrame({"Stage": ["Raw events read", "WARN+ events analyzed", "Error templates", "Guides written",
                                     "Guides that used an LLM", "LLM calls"],
                           "Count": [fn.get("raw_events", 0), fn.get("analyzed_events", 0), fn.get("templates", 0),
                                     fn.get("guides", 0), fn.get("guides_llm", 0), fn.get("llm_calls", 0)]})
    if stages["Count"].sum():
        st.altair_chart(bar_chart(stages, "Count", "Stage", "Count", sort=False), width="stretch")
    else:
        empty_state("hourglass_empty", "No events read yet")
    st.html(f'<div class="foot">{icon("info")}Tokens used: {num(fn.get("tokens"))} · guide cache hits: '
            f'{num(fn.get("cache_hits"))} · LLM: {esc(ins.get("llm"))}. Clustering means a model sees one template, '
            f'not every line.</div>')
with c2, st.container(key="card_cats"):
    st.html(f'<div class="card-h"><span class="t">{icon("category")}Errors by category</span>'
            f'<span class="s">events in all templates</span></div>')
    cats = pd.DataFrame(ins.get("by_category") or [])
    if not cats.empty:
        cats["category"] = cats["category"].fillna("Unclassified")
        st.altair_chart(bar_chart(cats, "events", "category", "Events"), width="stretch")
    else:
        empty_state("hourglass_empty", "No data yet")

c3, c4 = st.columns(2, gap="medium")
with c3, st.container(key="card_calib"):
    st.html(f'<div class="card-h"><span class="t">{icon("balance")}Confidence calibration</span>'
            f'<span class="s">do high-confidence guides get accepted more often?</span></div>')
    if ins.get("calibration"):
        rows = [{"Band": band_chip(r["band"], short=True), "Rated": num(r["rated"]),
                 "Accepted": f'<span class="meter" style="width:90px"><i style="width:{float(r["accepted"]) * 100:.0f}%"></i>'
                             f'</span>{float(r["accepted"]):.0%}'} for r in ins["calibration"]]
        table([("Band", "nowrap"), ("Rated", "num"), ("Accepted", "nowrap")], rows, key="calib")
    else:
        empty_state("rate_review", "No ratings yet", "Rate a few guides with Accept, Correct or Reject to see calibration.")
    cal = ins.get("calibration_over_time") or []
    if cal:
        cdf = pd.DataFrame(cal)
        cdf["day"] = pd.to_datetime(cdf["day"])
        cdf["Band"] = cdf["band"].map(lambda b: {"high": "High", "medium": "Medium", "low": "Low"}.get(b, b))
        st.html('<div class="eyebrow" style="margin:14px 0 0 0">Confidence against acceptance, per band and day</div>')
        st.altair_chart(calibration_chart(cdf, [b for b in ("High", "Medium", "Low") if b in set(cdf["Band"])]),
                        width="stretch")
        st.caption("Points on the dashed line are perfectly calibrated; below it the guides were more confident than "
                   "engineers found them. Point size = guides rated.")
    bands = ins.get("bands") or {}
    if bands:
        st.html('<div class="chips" style="margin-top:12px"><span class="muted" style="font-size:12px">Guides by band</span>'
                + "".join(chip(f"{k.title()} · {num(v)}", BANDS[k][0], BANDS[k][1], title=BANDS[k][2]) for k, v in
                          sorted(bands.items(), key=lambda kv: list(BANDS).index(kv[0]) if kv[0] in BANDS else 9) if k in BANDS)
                + "</div>")
with c4, st.container(key="card_privacy"):
    st.html(f'<div class="card-h"><span class="t">{icon("shield")}Privacy</span>'
            f'<span class="s">values masked before storage or any model call</span></div>')
    masked = ins.get("masked") or {}
    if masked:
        mdf = pd.DataFrame([{"Type": k.replace("_", " ").title(), "Masked": v} for k, v in masked.items()])
        st.altair_chart(bar_chart(mdf, "Masked", "Type", "Values masked"), width="stretch")
    else:
        empty_state("shield", "Nothing masked yet")

# -- cross-client patterns --------------------------------------------------------------------------------------------------------
cc = ins.get("cross_client")
if cc is not None:
    section_title("Shared failure patterns across clients", "anonymised: counts, the shared signature and the fix that "
                  "worked; never raw lines or other clients' names", ic="diversity_3",
                  right=chip("On" if cc.get("enabled") else "Off", "good" if cc.get("enabled") else "neutral",
                             "toggle_on" if cc.get("enabled") else "toggle_off"))
    if not cc.get("enabled"):
        notice("deploy", "gavel", esc(cc.get("note") or "Off. Sharing patterns across clients needs each client's contract "
                                    "approval; it is switched on in the configuration."))
    elif not cc.get("patterns"):
        empty_state("diversity_3", "No shared pattern yet", esc(cc.get("note") or ""))
    else:
        rows = []
        for p in cc["patterns"]:
            fix = p.get("fix") or {}
            clients = "".join(chip(c, "accent", "apartment") for c in p.get("your_clients") or []) + \
                "".join(chip(c, "outline", "visibility_off", title="Another client, anonymised") for c in p.get("other_clients") or [])
            rows.append({"Pattern": f'<b>{esc(p.get("pattern"))}</b><div class="tpl-meta">{esc(p.get("category") or "")}</div>'
                                    + (f'<div class="tpl" style="margin-top:4px">{esc(p["example_template"])}</div>'
                                       if p.get("example_template") else ""),
                         "Clients": f'<div class="chips">{clients}</div><div class="muted" style="font-size:11.5px;'
                                    f'margin-top:3px">{num(p.get("clients"))} clients</div>',
                         "Signatures": num(p.get("clusters")), "Events": num(p.get("events")),
                         "What fixed it": (f'{cite_chip(fix.get("kb_id"))} {esc(fix.get("title") or "")}<div class="muted" '
                                           f'style="font-size:11.5px;margin-top:3px">{esc(fix.get("first_step") or "")}</div>'
                                           if fix else '<span class="muted">no shared fix yet</span>')})
        table([("Pattern", ""), ("Clients", "wide"), ("Signatures", "num"), ("Events", "num"), ("What fixed it", "")],
              rows, key="cross_client",
              caption=esc(cc.get("note") or "") + f' Participating: {esc(", ".join(cc.get("participants") or []))}.')

st.html(f'<div class="card-h" style="margin:18px 0 8px 0"><span class="t" style="font-size:15.5px">'
        f'{icon("leaderboard")}Most frequent templates</span><span class="s">all time · select a row to open its guide</span></div>')
top = ins.get("top_templates") or []
if top:
    rows = [{
        "id": r["cluster_id"],
        "Template": f'<div class="tpl">{esc(r["template"])}</div><div class="tpl-meta"><span class="mono">'
                    f'{esc(r["cluster_id"])}</span></div>',
        "Application": svc_label(r["service"], colors),
        "Events": num(r.get("count")),
        "Category": esc(r.get("category") or "Unclassified"),
    } for r in top]
    clicked = table([("Template", ""), ("Application", "nowrap"), ("Events", "num"), ("Category", "wrap")], rows,
                    key="top_templates", row_id="id")
    if clicked:
        st.session_state["cluster"] = clicked
        st.switch_page("views/guide.py")
else:
    empty_state("inbox", "No templates yet")
