import json
from datetime import datetime, timezone

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    ROLE_LABEL,
    card,
    chip,
    compact,
    empty_state,
    esc,
    hhmm,
    icon,
    kpis,
    num,
    page_header,
    section_title,
    show,
    table,
)

page_header("Governance", "Who can see and do what, how personal data is masked, how long data is kept, which model calls "
                          "were made, and the audit log of every action.")

g = client.optional("/admin/governance")
if not g:
    empty_state("admin_panel_settings", "Governance details are not available yet",
                "They appear as soon as the API serves /admin/governance. The audit log is below.")
    g = {}

users = g.get("users") or []
roles_map = g.get("roles") or {}
personas = g.get("personas") or {}
masking = g.get("masking") or {}
ret = g.get("retention") or {}
llm = g.get("llm") or {}
calls = g.get("llm_calls") or []

if g:
    masked = sum(int(r.get("count") or 0) for r in masking.get("rules") or [])
    limited = sum(1 for u in users if "*" not in (u.get("tenants") or ["*"]))
    kpis([
        {"label": "Users", "icon": "group", "value": num(len(users)),
         "context": f"{num(limited)} limited to named clients" if limited else "all see every client"},
        {"label": "Values masked", "icon": "visibility_off", "value": compact(masked),
         "context": "before storage and any model call"},
        {"label": "Stored events", "icon": "database", "value": compact(ret.get("stored_events")),
         "context": f'kept {num(ret.get("hours"))} h · max {compact(ret.get("max_events"))}'},
        {"label": "Model calls", "icon": "psychology", "value": num(llm.get("calls", len(calls))),
         "context": esc(llm.get("active") or "none") if llm.get("active") not in (None, "none") else "evidence mode · no LLM"},
    ])

    # -- users and access -------------------------------------------------------------------------------------------------
    section_title("Users and access", "role = permissions · persona = landing page and emphasis · clients = tenant scope",
                  ic="group")
    out = []
    for u in users:
        ten = u.get("tenants") or ["*"]
        scope = (chip("All clients", "outline", "apartment") if "*" in ten else
                 "".join(chip(t, "accent", "lock_person") for t in ten))
        p = personas.get(u.get("persona") or "", {})
        out.append({"User": f'<b>{esc(u.get("display_name"))}</b><div class="muted mono" style="font-size:11.5px">'
                            f'{esc(u.get("username"))}</div>',
                    "Role": esc(ROLE_LABEL.get(u.get("role"), u.get("role") or "")),
                    "Persona": esc(p.get("label") or u.get("persona") or "–"),
                    "Clients": f'<div class="chips">{scope}</div>'})
    table([("User", ""), ("Role", "nowrap"), ("Persona", "nowrap"), ("Clients", "")], out, key="gov_users")

    left, right = st.columns([1.35, 1], gap="medium")
    with left:
        role_keys = [r for r in ("viewer", "engineer", "sre", "knowledge_manager", "admin")
                     if any(r in v for v in roles_map.values())]
        role_keys += sorted({r for v in roles_map.values() for r in v} - set(role_keys))
        head = "".join(f"<th>{esc(ROLE_LABEL.get(r, r))}</th>" for r in role_keys)
        body = "".join(
            f'<tr><td>{esc(perm)}</td>' + "".join(
                f'<td>{icon("check", "y") if r in roles else "<span class=n>–</span>"}</td>' for r in role_keys) + "</tr>"
            for perm, roles in roles_map.items())
        show(card(f'<table class="pm"><thead><tr><th>Permission</th>{head}</tr></thead><tbody>{body}</tbody></table>',
                  "Permissions by role", ic="key", sub="enforced by the API on every request"))
    with right:
        body = "".join(f'<div class="irow"><span>{chip(p.get("label") or k, "accent", "person")}</span>'
                       f'<div><div class="m" style="margin-top:3px">{esc(p.get("focus") or "")}</div></div>'
                       f'<span class="muted" style="font-size:11.5px">lands on {esc(p.get("landing") or "–")}</span></div>'
                       for k, p in personas.items())
        show(card(f'<div class="ilist">{body}</div>', "Personas", ic="badge",
                  sub="change the landing page and emphasis, never the permissions"))

        # -- retention -------------------------------------------------------------------------------------------------
        oldest = ret.get("oldest")
        kv = [("Keep events for", f'{num(ret.get("hours"))} hours'), ("At most", f'{num(ret.get("max_events"))} events'),
              ("Stored now", f'{num(ret.get("stored_events"))} events'),
              ("Oldest event", f'{esc((oldest or "–")[:10])} {esc(hhmm(oldest))} UTC' if oldest else "–")]
        show(card('<div class="kv" style="margin-top:0">' + "".join(f'<div class="k">{k}</div><div class="v">{v}</div>'
                                                                      for k, v in kv) + "</div>",
                  "Retention", ic="auto_delete", sub="older events are deleted automatically"))

    # -- masking ------------------------------------------------------------------------------------------------------------
    rules = masking.get("rules") or []
    section_title("Masking", esc(f'applied {masking.get("when") or "before storage"}'), ic="visibility_off",
                  right=chip("Presidio NER on" if masking.get("presidio") else "Presidio NER off",
                             "good" if masking.get("presidio") else "neutral", "person_search")
                  + chip("IP addresses masked" if masking.get("mask_ips") else "IP addresses kept",
                         "good" if masking.get("mask_ips") else "warning", "lan"))
    table([("Entity", "nowrap"), ("What it covers", ""), ("Patterns", "num"), ("Values masked", "num")],
          [{"Entity": f'<span class="mono">{esc(r.get("name"))}</span>', "What it covers": esc(r.get("description")),
            "Patterns": num(r.get("patterns")), "Values masked": num(r.get("count"))} for r in rules], key="gov_mask",
          caption="Masked values are replaced by a typed placeholder such as &lt;EMAIL&gt; before anything is stored.")

    # -- model calls ------------------------------------------------------------------------------------------------------------
    section_title("Model calls", "every call to a language model: purpose, model and tokens; prompts are masked first",
                  ic="psychology")
    if calls:
        rows = [{"Time (UTC)": f'<span class="mono">{esc((c.get("ts") or "")[:10])} {esc(hhmm(c.get("ts"), True))}</span>',
                 "Purpose": esc((c.get("purpose") or "").replace("_", " ")), "Model": f'<span class="mono">{esc(c.get("model"))}</span>',
                 "Tokens in · out": f'{num(c.get("prompt_tokens"))} · {num(c.get("completion_tokens"))}',
                 "Incident": f'<span class="mono">{esc(c.get("cluster_id") or "–")}</span>',
                 "Result": chip("OK", "good", "check_circle") if c.get("ok") else chip("Failed", "critical", "error")}
                for c in calls[:50]]
        table([("Time (UTC)", "nowrap"), ("Purpose", "nowrap"), ("Model", "nowrap"), ("Tokens in · out", "num"),
               ("Incident", "nowrap"), ("Result", "nowrap")], rows, key="gov_llm",
              caption=f"Latest {len(rows)} of {len(calls)} calls loaded.")
    else:
        st.html(f'<div class="oneline">{icon("psychology")}No model calls recorded: the analyzer is running in evidence mode '
                'or no guide needed a model yet.</div>')

# -- audit log ------------------------------------------------------------------------------------------------------------------
section_title("Audit log", "every sign-in, data access and action, newest first", ic="policy")
audit = client.safe(client.get, "/audit", limit=200) or []
if audit:
    verbs = {"login": "login", "login_failed": "block", "view_cluster": "visibility", "ask": "forum", "upload": "upload_file",
             "reset": "restart_alt", "test_source": "network_check", "kb_reload": "sync", "demo_inject": "bolt",
             "regenerate_guide": "refresh", "view_governance": "admin_panel_settings", "kb_propose": "edit_note",
             "kb_review": "fact_check", "handoff": "outgoing_mail"}
    acts = sorted({str(a.get("action") or "") for a in audit})
    f1, f2, _ = st.columns([1.6, 1.4, 2])
    pick = f1.multiselect("Action", acts, placeholder="All actions", key="audit_actions",
                          format_func=lambda a: a.replace("_", " "))
    who = f2.multiselect("User", sorted({str(a.get("user") or "") for a in audit}), placeholder="All users", key="audit_users")
    view = [a for a in audit if (not pick or a.get("action") in pick) and (not who or a.get("user") in who)]
    show_all = st.toggle(f"Show all {len(view)} matching entries", key="audit_all") if len(view) > 15 else True
    rows = []
    for a in view[:200 if show_all else 15]:
        try:
            when = datetime.fromtimestamp(float(a["ts"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            when = str(a.get("ts"))
        act = str(a.get("action") or "")
        ic = verbs.get(act, "thumbs_up_down" if act.startswith("feedback") else "radio_button_unchecked")
        detail = a.get("detail") or ""
        try:
            dd = json.loads(detail) if detail else {}
            detail = " · ".join(f"{k}={v}" for k, v in dd.items() if v not in (None, "", [], {}))
        except (TypeError, ValueError, AttributeError):
            pass
        rows.append({"Time (UTC)": f'<span class="mono">{esc(when)}</span>',
                     "User": f'<b>{esc(a.get("user"))}</b> <span class="muted">{esc(ROLE_LABEL.get(a.get("role"), a.get("role") or ""))}</span>',
                     "Action": f'<span class="svc">{icon(ic)}{esc(act.replace("_", " "))}</span>',
                     "Detail": f'<span class="mono" style="color:var(--ink-2)">{esc(str(detail)[:140])}</span>',
                     "Rows": num(a.get("result_size")) if a.get("result_size") is not None else '<span class="muted">–</span>'})
    table([("Time (UTC)", "nowrap"), ("User", "nowrap"), ("Action", "nowrap"), ("Detail", ""), ("Rows", "num")], rows,
          key="audit_table", caption=f"Showing {len(rows)} of {len(view)} matching entries (latest {len(audit)} loaded).")
else:
    empty_state("policy", "No audit entries yet")
