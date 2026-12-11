import re

import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    band_chip,
    bar_chart,
    card,
    chip,
    cite_chip,
    compact,
    empty_state,
    esc,
    hhmm,
    icon,
    kpis,
    narrative,
    num,
    page_header,
    queue_chip,
    section_title,
    sev_chip,
    show,
    sla_chip,
    sla_tiles,
    table,
)

STATUS = {"new": ("accent", "fiber_new", "New"), "ongoing": ("serious", "autorenew", "Ongoing"),
          "quiet": ("good", "do_not_disturb_on", "Gone quiet")}
_TPL = re.compile(r"\[(tpl-\d+)\]")


def with_ids(markup: str) -> str:
    """Signature ids in the narrative ([tpl-0016]) as mono tags."""
    return _TPL.sub(lambda m: f'<span class="tag" style="font-family:var(--font-mono)">{m.group(1)}</span>', markup)


def download(path: str, fallback: str, name: str, key: str, **params) -> None:
    try:
        text = client.get_text(path, **params)
    except client.ApiError:
        text = fallback
    st.download_button("Download Markdown", text or "", file_name=name, mime="text/markdown", icon=":material/download:",
                       key=key, disabled=not text)


def open_cluster(cid: str | None) -> None:
    if cid:
        st.session_state["cluster"] = cid
        st.switch_page("views/guide.py")


head_l, head_r = st.columns([3, 1.4], vertical_alignment="bottom")
with head_l:
    page_header("Reports", "A shift handover and a service health report, written from the analyzed incidents. Every "
                           "figure comes from the data; download either as Markdown for the ticket or the e-mail.")
kind = head_r.segmented_control("Report", ["handover", "health"], default="handover", key="rep_kind",
                                format_func=lambda k: "Shift handover" if k == "handover" else "Service health") or "handover"

# -- shift handover --------------------------------------------------------------------------------------------------------------
if kind == "handover":
    c1, c2, c3, _ = st.columns([1.3, 1, 1.2, 2.5], vertical_alignment="bottom")
    hours = c1.selectbox("Shift length", [4, 8, 12, 24], index=1, key="rep_hours", format_func=lambda h: f"Last {h} hours")
    fresh = c2.button("Rebuild", icon=":material/refresh:", help="Reports are cached for 5 minutes; rebuild now")
    h = client.optional("/reports/handover", hours=hours, fresh="true" if fresh else None)
    if not h:
        empty_state("summarize", "Reports are not available yet", "They appear as soon as the API serves /reports/handover.")
        st.stop()
    with c3:
        download("/reports/handover.md", h.get("markdown") or "", f"shift-handover-{(h.get('shift_end') or '')[:16]}.md",
                 "dl_handover", hours=hours)

    st.html(f'<div class="eyebrow" style="margin:6px 0 6px 0">Shift {esc(hhmm(h.get("shift_start")))} – '
            f'{esc(hhmm(h.get("shift_end")))} UTC · {esc((h.get("shift_end") or "")[:10])}</div>')
    st.html(with_ids(narrative(h.get("narrative"), h.get("by"), h.get("generated_at"))))
    cnt = h.get("counts") or {}
    st.html('<div class="counts">'
            + chip(f'{num(cnt.get("open"))} open', "neutral", "inbox")
            + chip(f'{num(cnt.get("new"))} new', "accent", "fiber_new")
            + chip(f'{num(cnt.get("ongoing"))} ongoing', "serious", "autorenew")
            + chip(f'{num(cnt.get("quiet"))} gone quiet', "good", "do_not_disturb_on")
            + chip(f'{num(cnt.get("at_risk"))} at SLA risk', "warning" if cnt.get("at_risk") else "neutral", "schedule")
            + "</div>")

    section_title("Open at handover", "newest and most severe first · select a row to open it in the incident workspace",
                  ic="assignment")
    rows = [r for r in h.get("open") or [] if client.in_tenant(r)]
    if rows:
        out = []
        for r in rows:
            tone, ic, lab = STATUS.get(r.get("status"), ("neutral", "help", r.get("status") or "–"))
            acc = (f'<div class="muted" style="font-size:11.5px;margin-top:4px">{icon("thumb_up")} accepted by '
                   f'{esc(r["accepted_by"])}</div>') if r.get("accepted_by") else ""
            hand = (f'<div class="muted" style="font-size:11.5px;margin-top:2px">{icon("outgoing_mail")} '
                    f'{num(len(r["handoffs"]))} hand-off{"s" if len(r["handoffs"]) != 1 else ""}</div>') if r.get("handoffs") else ""
            out.append({
                "id": r["cluster_id"], "Status": chip(lab, tone, ic), "Severity": sev_chip(r.get("severity")),
                "Incident": f'<div class="tpl">{esc(r.get("guide_summary") or r.get("template"))}</div><div class="tpl-meta">'
                            f'<span class="mono">{esc(r["cluster_id"])}</span><span>{esc(r.get("service"))}</span>'
                            f'<span>{esc(r.get("client") or "")}</span></div>',
                "In shift": num(r.get("events_in_shift")),
                "SLA": f'<span title="{esc(r.get("sla_summary") or "")}">{sla_chip(r.get("sla_status"))}</span>'
                       if r.get("sla_status") else '<span class="muted">–</span>',
                "Next": f'{queue_chip(r.get("queue"))}<div class="muted" style="font-size:11.5px;margin-top:4px">'
                        f'{esc(r.get("who") or "")}</div>',
                "Guide": (band_chip(r.get("band"), r.get("confidence"), short=True) if r.get("band") else
                          '<span class="muted">none yet</span>') + acc + hand,
            })
        open_cluster(table([("Status", "nowrap"), ("Severity", "nowrap"), ("Incident", ""), ("In shift", "num"),
                            ("SLA", "nowrap"), ("Next", "wrap"), ("Guide", "nowrap")], out, key="rep_open", row_id="id",
                           caption="In shift = events during this shift · hover the SLA chip for the prediction"))
    else:
        empty_state("task_alt", "Nothing open at handover", "No error signature had events during this shift.")

    left, right = st.columns(2, gap="medium")
    with left:
        deps = h.get("deployments") or []
        body = "".join(f'<div class="irow"><span>{icon("rocket_launch")}</span><div><div class="t">'
                       f'<b>{esc(d.get("service"))}</b> <span class="vers">{esc(d.get("version"))}</span></div></div>'
                       f'<div class="r"><span class="age">{esc(hhmm(d.get("time")))}</span></div></div>' for d in deps)
        show(card(f'<div class="ilist">{body}</div>' if deps else '<div class="muted" style="font-size:13px">No releases.</div>',
                  "Releases this shift", ic="rocket_launch", sub="UTC"))
    with right:
        acts = h.get("actions") or []
        verbs = {"accept": ("good", "thumb_up", "Accepted"), "reject": ("critical", "thumb_down", "Rejected"),
                 "correct": ("accent", "edit", "Corrected"), "handoff": ("neutral", "outgoing_mail", "Handed off")}
        items = []
        for a in acts[-12:][::-1]:
            tone, ic, lab = verbs.get(a.get("action"), ("neutral", "bolt", a.get("action") or "Action"))
            items.append(f'<div class="irow"><span>{chip(lab, tone, ic)}</span><div><div class="t">{esc(a.get("user"))} · '
                         f'<span class="mono">{esc(a.get("cluster_id"))}</span></div></div><div class="r">'
                         f'<span class="muted" style="font-size:12px">{esc(hhmm(a.get("ts")))}</span></div></div>')
        body = "".join(items)
        show(card(f'<div class="ilist">{body}</div>' if acts else
                  '<div class="muted" style="font-size:13px">No feedback or hand-offs recorded this shift.</div>',
                  "What the team did", ic="groups", sub="feedback and hand-offs, newest first"))
    quiet = h.get("quiet") or []
    if quiet:
        st.caption("Gone quiet this shift (no events in the last part of the shift): " + ", ".join(quiet))

# -- service health ----------------------------------------------------------------------------------------------------------------
else:
    c1, c2, c3, _ = st.columns([1.3, 1, 1.2, 2.5], vertical_alignment="bottom")
    period = c1.selectbox("Period", ["day", "week"], key="rep_period",
                          format_func=lambda p: "Last 24 hours" if p == "day" else "Last 7 days")
    fresh = c2.button("Rebuild", icon=":material/refresh:", help="Reports are cached for 5 minutes; rebuild now")
    r = client.optional("/reports/health", period=period, fresh="true" if fresh else None)
    if not r:
        empty_state("summarize", "Reports are not available yet", "They appear as soon as the API serves /reports/health.")
        st.stop()
    with c3:
        download("/reports/health.md", r.get("markdown") or "", f"service-health-{period}-{(r.get('end') or '')[:10]}.md",
                 "dl_health", period=period)

    st.html(f'<div class="eyebrow" style="margin:6px 0 6px 0">{esc((r.get("start") or "")[:16].replace("T", " "))} – '
            f'{esc((r.get("end") or "")[:16].replace("T", " "))} UTC</div>')
    st.html(with_ids(narrative(r.get("narrative"), r.get("by"), r.get("generated_at"))))

    er, conf, fb = r.get("errors") or {}, r.get("confidence") or {}, r.get("feedback") or {}
    this, prev = er.get("this_period") or 0, er.get("previous_period") or 0
    word = "today" if period == "day" else "this week"
    kpis([
        {"label": f"Errors {word}", "icon": "error", "value": compact(this),
         "context": (f'{"↑" if this >= prev else "↓"} {abs(this - prev) / prev:.0%} vs the previous {period}' if prev
                     else f"none in the previous {period}")},
        {"label": "Guide confidence", "icon": "verified",
         "value": f'{conf["avg"]:.2f}' if conf.get("avg") is not None else "–",
         "context": f'{num(conf.get("high"))} high · {num(conf.get("medium"))} medium · {num(conf.get("low"))} low'},
        {"label": "Guides accepted", "icon": "thumb_up",
         "value": f'{fb["rate"]:.0%}' if fb.get("rate") is not None else "–",
         "context": f'{num(fb.get("accepted"))} of {num(fb.get("rated"))} rated'},
        {"label": "Knowledge gaps", "icon": "help_center",
         "value": num(len((r.get("knowledge_gaps") or {}).get("no_match") or [])),
         "context": "signatures with no knowledge match", "attn": bool((r.get("knowledge_gaps") or {}).get("no_match"))},
    ])

    left, right = st.columns([1.35, 1], gap="medium")
    with left:
        causes = r.get("top_causes") or []
        if causes:
            body = "".join(f'<div class="irow"><span class="age" style="min-width:52px">{compact(c.get("events"))}</span>'
                           f'<div><div class="t">{esc(c.get("cause"))}</div><div class="m">{num(c.get("clusters"))} '
                           f'signature{"s" if c.get("clusters") != 1 else ""} · events</div></div>'
                           f'<div class="r">{cite_chip(c["kb_id"]) if c.get("kb_id") else chip("no KB", "outline", "help")}'
                           f'</div></div>' for c in causes[:8])
            show(card(f'<div class="ilist">{body}</div>', "Top root causes", ic="target",
                      sub="by events; the knowledge article that explains each"))
    with right, st.container(key="card_health_sla"):
        st.html(f'<div class="card-h"><span class="t">{icon("timer")}SLA</span><span class="s">open incidents at the end of '
                f'the period</span></div>')
        st.html(sla_tiles(r.get("sla") or {}))
        cats = r.get("categories") or []
        if cats:
            st.html('<div class="eyebrow" style="margin:16px 0 0 0">Events by category</div>')
            df = pd.DataFrame(cats).rename(columns={"category": "Category", "events": "Events"})
            st.altair_chart(bar_chart(df, "Events", "Category", "Events"), width="stretch")

    rec = r.get("recurring") or []
    if rec:
        section_title("Most persistent signatures", "seen on the most days, then the most events", ic="repeat")
        out = [{"id": x["cluster_id"], "Signature": f'<div class="tpl">{esc(x.get("template"))}</div><div class="tpl-meta">'
                f'<span class="mono">{esc(x["cluster_id"])}</span><span>{esc(x.get("service"))}</span></div>',
                "Client": esc(x.get("client") or "–"), "Days seen": num(x.get("days_seen")),
                "Events": num(x.get("events")), "Category": esc(x.get("category") or "")} for x in rec[:10]]
        open_cluster(table([("Signature", ""), ("Client", "nowrap"), ("Days seen", "num"), ("Events", "num"),
                            ("Category", "wrap")], out, key="rep_rec", row_id="id"))

    gaps = r.get("knowledge_gaps") or {}
    nm, od, mr = gaps.get("no_match") or [], gaps.get("outdated") or [], gaps.get("missing_runbooks") or []
    section_title("Knowledge gaps", "what the knowledge managers should write or review next", ic="help_center")
    g1, g2, g3 = st.columns(3, gap="medium")
    with g1:
        body = "".join(f'<div class="irow"><span class="mono" style="font-size:11.5px">{esc(x.get("cluster_id"))}</span>'
                       f'<div><div class="t">{esc((x.get("template") or "")[:90])}</div><div class="m">{esc(x.get("service"))}'
                       f' · {num(x.get("events"))} events</div></div><span></span></div>' for x in nm[:6])
        show(card(f'<div class="ilist">{body}</div>' if nm else '<div class="muted" style="font-size:13px">None.</div>',
                  "No knowledge match", ic="search_off", right=chip(num(len(nm)), "warning" if nm else "neutral")))
    with g2:
        body = "".join(f'<div class="irow">{cite_chip(x.get("id"))}<div><div class="t">{esc(x.get("title"))}</div>'
                       f'<div class="m">{esc(x.get("reason"))}</div></div><span></span></div>' for x in od[:6])
        show(card(f'<div class="ilist">{body}</div>' if od else '<div class="muted" style="font-size:13px">None.</div>',
                  "Outdated articles", ic="history_toggle_off", right=chip(num(len(od)), "warning" if od else "neutral")))
    with g3:
        body = "".join(f'<div class="irow"><span>{icon("menu_book")}</span><div><div class="t">{esc(x.get("service"))}</div>'
                       f'<div class="m">{esc(x.get("reason"))}</div></div><span></span></div>' for x in mr[:6])
        show(card(f'<div class="ilist">{body}</div>' if mr else '<div class="muted" style="font-size:13px">None.</div>',
                  "Missing runbooks", ic="menu_book", right=chip(num(len(mr)), "warning" if mr else "neutral")))
