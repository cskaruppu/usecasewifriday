import json
from typing import Any

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    chip,
    empty_state,
    esc,
    hhmm,
    icon,
    notice,
    num,
    page_header,
    section_title,
    table,
)

MASK = "********"
KIND = {"source": ("Log source", "database"), "knowledge": ("Knowledge", "menu_book"), "handoff": ("Hand-off", "outgoing_mail")}
STATE = {"ready": ("good", "check_circle", "Ready"), "cooling_down": ("warning", "hourglass_top", "Cooling down"),
         "disabled": ("neutral", "block", "Disabled")}
EFFORT = ["low", "medium", "high"]

page_header("Integrations", "Connect log platforms, knowledge sources and hand-off targets, and choose the AI model. "
                            "Every connection is read-only; hand-offs only create a ticket or post a message. Secrets are "
                            "never shown again after saving.")

catalog = client.optional("/integrations/catalog", default=None)
if catalog is None:
    empty_state("cable", "Integrations are not available yet", "They appear as soon as the API serves /integrations.")
    st.stop()
SPECS = {(c["kind"], c["type"]): c for c in catalog}


def _get(cfg: dict[str, Any], key: str) -> Any:
    node: Any = cfg
    for part in key.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def field_widget(f: dict[str, Any], value: Any, prefix: str) -> Any:
    """One catalog field as a widget; returns the form value (secrets: the mask keeps the stored one)."""
    key, label, typ = f["key"], f["label"] + (" *" if f.get("required") else ""), f["type"]
    wkey, helptxt = f"{prefix}_{key}", f.get("help") or None
    val = f.get("default") if value is None else value
    if typ == "password":
        has = bool(value)
        out = st.text_input(label, type="password", key=wkey, help=helptxt,
                            placeholder="stored · leave empty to keep it" if has else "never shown again after saving")
        return out if out else (MASK if has and value == MASK else value if has else None)
    if typ == "bool":
        return st.toggle(label, value=bool(val), key=wkey, help=helptxt)
    if typ == "number":
        return st.number_input(label, value=float(val) if val is not None else None, key=wkey, help=helptxt,
                               placeholder="default")
    if typ == "select":
        opts = f.get("options") or []
        return st.selectbox(label, opts, index=opts.index(val) if val in opts else 0, key=wkey, help=helptxt,
                            format_func=lambda o: o or "(none)")
    if typ == "list":
        if f.get("options"):
            return st.multiselect(label, f["options"], default=[v for v in (val or []) if v in f["options"]], key=wkey,
                                  help=helptxt)
        return st.text_input(label, value=", ".join(val or []) if isinstance(val, list) else (val or ""), key=wkey,
                             help=(helptxt or "") + " Comma-separated.")
    if f.get("format") == "json":
        text = json.dumps(val, indent=2) if isinstance(val, (dict, list)) else (val or "")
        return st.text_area(label, value=text, key=wkey, help=helptxt, height=110, placeholder='{"key": "value"}')
    return st.text_input(label, value="" if val is None else str(val), key=wkey, help=helptxt)


def show_status(res: dict[str, Any]) -> None:
    ok = res.get("ok")
    notice("good" if ok else "critical", "check_circle" if ok else "error",
           f'<b>{"Connected" if ok else "Not connected"}.</b> {esc(res.get("detail") or "")}'
           + (f' <span class="muted">({num(res.get("latency_ms"))} ms)</span>' if res.get("latency_ms") else ""))


def integration_form(spec: dict[str, Any], existing: dict[str, Any] | None = None) -> None:
    kind, typ = spec["kind"], spec["type"]
    prefix = f"ig_{kind}_{typ}_{(existing or {}).get('name', 'new')}"
    cfg = (existing or {}).get("config") or {}
    docs = f' <span class="mono">See {esc(spec["docs"])}.</span>' if spec.get("docs") else ""
    st.html(f'<div class="muted" style="font-size:12.5px;margin-bottom:6px">{esc(spec.get("description") or "")}{docs}</div>')
    with st.form(prefix, border=False):
        name = None
        if kind != "handoff":
            name = st.text_input("Name *", value=(existing or {}).get("name") or "", key=f"{prefix}_name",
                                 disabled=existing is not None, help="A short id, e.g. splunk-prod")
        fields = spec.get("fields") or []
        main = [f for f in fields if f.get("required") or f.get("secret") or f["key"] in ("url", "instance", "path")]
        rest = [f for f in fields if f not in main]
        values: dict[str, Any] = {}
        cols = st.columns(2)
        for i, f in enumerate(main):
            with cols[i % 2]:
                values[f["key"]] = field_widget(f, _get(cfg, f["key"]), prefix)
        with st.expander(f"More settings ({len(rest)})", icon=":material/tune:"):
            cols = st.columns(2)
            for i, f in enumerate(rest):
                with cols[i % 2]:
                    values[f["key"]] = field_widget(f, _get(cfg, f["key"]), prefix)
        enabled = st.toggle("Enabled", value=(existing or {}).get("enabled", True), key=f"{prefix}_enabled")
        b1, b2, _ = st.columns([1, 1, 3])
        test = b1.form_submit_button("Test", icon=":material/network_check:", width="stretch")
        save = b2.form_submit_button("Save", type="primary", icon=":material/save:", width="stretch")
    values = {k: v for k, v in values.items() if v not in (None, "", [])}
    nm = (existing or {}).get("name") or (name or "").strip()
    if test:
        try:
            res = client.post("/integrations/test", {"kind": kind, "type": typ, "config": values,
                                                     "name": (existing or {}).get("name")})
        except client.ApiError as exc:
            st.error(exc.detail, icon=":material/error:")
        else:
            show_status(res)
    if save:
        if kind != "handoff" and not nm:
            st.error("Give the integration a name.", icon=":material/error:")
            return
        try:
            out = client.post("/integrations", {"kind": kind, "type": typ, "name": nm or "", "config": values,
                                                "enabled": enabled})
        except client.ApiError as exc:
            st.error(exc.detail, icon=":material/error:")
        else:
            st.success(f'Saved {"and applied " if out.get("applied") else ""}to {out.get("saved_to")}.', icon=":material/check:")
            for w in out.get("warnings") or []:
                st.warning(w, icon=":material/warning:")
            if out.get("secrets_to_persist"):
                st.caption(out.get("note") or "Set these secrets permanently:")
                st.code("\n".join(s.get("powershell") or s.get("env") for s in out["secrets_to_persist"]), language=None)


tab_list, tab_add, tab_ai = st.tabs(["Connected", "Add an integration", "AI model"])

# -- connected -----------------------------------------------------------------------------------------------------------------
with tab_list:
    items = client.optional("/integrations", default=[]) or []
    if not items:
        empty_state("cable", "Nothing connected yet", "Add a log platform, a knowledge source or a hand-off target.")
    rows = []
    for it in items:
        lab, ic = KIND.get(it.get("kind"), (it.get("kind"), "link"))
        stt = it.get("status") or {}
        if stt.get("last_error"):
            health = chip("Error", "critical", "error", title=stt["last_error"])
        elif stt.get("last_warning"):
            health = chip("Warning", "warning", "warning", title=stt["last_warning"])
        elif it.get("enabled"):
            health = chip("OK", "good", "check_circle")
        else:
            health = chip("Off", "neutral", "block")
        detail = []
        if stt.get("last_poll"):
            detail.append(f'last poll {hhmm(stt["last_poll"], True)} UTC')
        if stt.get("events_read") is not None:
            detail.append(f'{num(stt["events_read"])} events read')
        if stt.get("serves"):
            detail.append("serves " + ", ".join(stt["serves"]))
        if it.get("unset_env"):
            detail.append("unset: " + ", ".join(it["unset_env"]))
        rows.append({"Integration": f'<b>{esc(it.get("title"))}</b><div class="muted mono" style="font-size:11.5px">'
                                    f'{esc(it.get("name"))}</div>',
                     "Kind": chip(lab, "outline", ic), "Status": health,
                     "Detail": f'<span class="muted" style="font-size:12px">{esc(" · ".join(detail))}</span>',
                     "Origin": esc("added here" if it.get("added_in_ui") else "config file"
                                   + (" · overridden here" if it.get("overrides_config") else ""))})
    if rows:
        table([("Integration", ""), ("Kind", "nowrap"), ("Status", "nowrap"), ("Detail", ""), ("Origin", "nowrap")], rows,
              key="ig_list")
        names = {f'{it["kind"]}:{it["name"]}': it for it in items}
        pick = st.selectbox("Edit an integration", ["—"] + list(names), key="ig_edit",
                            format_func=lambda k: k if k == "—" else f'{names[k].get("title")} · {names[k].get("name")}')
        if pick != "—":
            it = names[pick]
            spec = SPECS.get((it["kind"], it["type"]))
            if spec:
                integration_form(spec, it)
                if it.get("added_in_ui") and st.button("Remove this integration", icon=":material/delete:",
                                                       key=f"ig_del_{pick}"):
                    try:
                        client.call("DELETE", f'/integrations/{it["name"]}', params={"kind": it["kind"]})
                    except client.ApiError as exc:
                        st.error(exc.detail, icon=":material/error:")
                    else:
                        st.toast("Removed.", icon=":material/delete:")
                        st.rerun()
            else:
                st.info("This integration type has no form; edit it in the configuration file.", icon=":material/info:")

# -- add -------------------------------------------------------------------------------------------------------------------------
with tab_add:
    k1, k2 = st.columns([1, 2.4], vertical_alignment="top")
    kind = k1.radio("Kind", list(KIND), format_func=lambda k: KIND[k][0], key="ig_kind")
    options = [c for c in catalog if c["kind"] == kind]
    with k2:
        typ = st.selectbox("Platform", [c["type"] for c in options], key=f"ig_type_{kind}",
                           format_func=lambda t: next(c["title"] for c in options if c["type"] == t))
        spec = SPECS[(kind, typ)]
        if kind == "handoff":
            st.html(f'<div class="chips" style="margin:2px 0 8px 0">{chip("Creates a ticket or posts a message only", "outline", "front_hand")}'
                    f'{chip("Never runs a resolution step", "outline", "block")}</div>')
        integration_form(spec)

# -- AI model ---------------------------------------------------------------------------------------------------------------------
with tab_ai:
    llm = client.optional("/settings/llm", default=None)
    if not llm:
        empty_state("psychology", "AI model settings are not available yet")
    else:
        providers = {p["provider"]: p for p in llm.get("providers") or []}
        chain = llm.get("chain") or []
        section_title("Fallback chain", "tried in order: when a tier fails it cools down and the next one answers",
                      ic="alt_route", right=chip(f'active: {llm.get("active") or "none"}', "accent", "psychology"))
        if chain:
            out = []
            for i, t in enumerate(chain):
                tone, ic, lab = STATE.get(t.get("state"), ("neutral", "help", t.get("state") or "–"))
                state = chip(lab + (f' · retry in {num(t["retry_in_s"])} s' if t.get("retry_in_s") else ""), tone, ic)
                tls = ""
                if t.get("tls") and "not" in str(t["tls"]).lower():
                    tls = chip("TLS NOT verified", "warning", "gpp_maybe", title=str(t["tls"]))
                elif t.get("tls"):
                    tls = chip(str(t["tls"]), "outline", "lock")
                priv = chip("minimal: no tools, guides capped at Verify first", "warning", "shield") \
                    if t.get("privilege") == "minimal" else chip(t.get("privilege") or "full", "outline", "shield")
                out.append({"#": f'<span class="age">{i + 1}</span>',
                            "Model": f'<b>{esc(t.get("name") or t.get("provider"))}</b><div class="muted mono" '
                                     f'style="font-size:11.5px">{esc(t.get("provider"))} · {esc(t.get("model") or "–")}</div>',
                            "State": state, "Privilege": priv, "TLS": tls or '<span class="muted">–</span>',
                            "Calls": f'{num(t.get("calls"))} · {num(t.get("failures"))} failed',
                            "Last": (f'<span class="muted" style="font-size:12px">ok {esc(hhmm(t.get("last_ok")))}</span>'
                                     if t.get("last_ok") else "")
                                    + (f'<div style="font-size:11.5px;color:#a12626">{esc(str(t["last_error"])[:140])}</div>'
                                       if t.get("last_error") else "")})
            table([("#", "num"), ("Model", ""), ("State", "nowrap"), ("Privilege", "wide"), ("TLS", "nowrap"),
                   ("Calls", "nowrap"), ("Last", "wide")], out, key="llm_chain")
            if any(t.get("tls") and "not" in str(t["tls"]).lower() for t in chain):
                notice("serious", "gpp_maybe", "<b>A tier does not verify TLS.</b> Its traffic could be intercepted. Set a "
                       "CA bundle for the gateway's corporate certificate instead of turning verification off.")
        if llm.get("last_error"):
            notice("critical", "error", f'<b>Last model error.</b> {esc(llm["last_error"])}')

        with st.container(border=True):
            st.markdown("**Automated GenAI Lab gateway check** · key, secure connection, API address, models this "
                        "key may use, one test question")
            g1, g2, _ = st.columns([1, 1, 2])
            run = g1.button("Run check", icon=":material/fact_check:", width="stretch", key="gw_check")
            fix = g2.button("Check and apply", icon=":material/auto_fix_high:", type="primary", width="stretch",
                            key="gw_fix", help="Uses the working address, model and TLS mode right away and saves "
                                               "them for the next start")
            if run or fix:
                with st.spinner("Checking the gateway…"):
                    res = client.post("/settings/llm/gateway-check", fix=bool(fix))
                for s in res.get("steps", []):
                    icon = "check_circle" if s["ok"] else "error" if s["ok"] is False else "info"
                    st.html(f'<div style="margin:2px 0"><span class="material-symbols-rounded" style="vertical-align:'
                            f'middle;font-size:18px;color:{"#1f8a4c" if s["ok"] else "#c0392b"}">{icon}</span> '
                            f'<b>{s["step"]}. {esc(s["title"])}</b> · {esc(s["detail"])}</div>')
                notice("good" if res.get("ok") else "critical", "check_circle" if res.get("ok") else "error",
                       "<b>The gateway works.</b>" + (" Applied: the app now uses it." if fix and res.get("ok") else "")
                       if res.get("ok") else "<b>Not working yet.</b> See the first red step.")

        def tier_form(cfg: dict[str, Any], prefix: str) -> dict[str, Any]:
            prov_keys = list(providers)
            prov = st.selectbox("Provider", prov_keys, index=prov_keys.index(cfg.get("provider")) if cfg.get("provider")
                                in prov_keys else 0, key=f"{prefix}_prov", format_func=lambda p: providers[p]["title"])
            p = providers.get(prov) or {}
            if p.get("help"):
                st.caption(p["help"])
            out: dict[str, Any] = {"provider": prov}
            if prov == "none":
                return out
            c1, c2 = st.columns(2)
            models = p.get("models") or []
            same = cfg.get("provider") == prov  # a different provider starts from its own defaults
            cur = (cfg.get("model") if same else None) or p.get("default_model") or ""
            base = (cfg.get("api_base") if same else None) or p.get("default_api_base") or ""
            wk = f"{prefix}_{prov}"  # per-provider widget keys, so switching provider does not keep old values
            with c1:
                if models:
                    choice = st.selectbox("Model", models + ["Other…"], index=models.index(cur) if cur in models else
                                          len(models), key=f"{wk}_model")
                    out["model"] = st.text_input("Model name", value=cur, key=f"{wk}_model_other") \
                        if choice == "Other…" else choice
                else:
                    out["model"] = st.text_input("Model", value=cur, key=f"{wk}_model_txt")
                out["api_base"] = st.text_input(
                    "Base URL", value=base, key=f"{wk}_base",
                    placeholder="Leave empty for the Claude API (api.anthropic.com)" if prov == "anthropic" else "",
                    help="Claude (Anthropic API): leave empty. The GenAI Lab gateway goes under "
                         "'OpenAI-compatible gateway' instead." if prov == "anthropic" else None)
                out["name"] = st.text_input("Label", value=cfg.get("name") or "", key=f"{prefix}_name",
                                            placeholder="e.g. GenAI Lab")
            with c2:
                has = bool(cfg.get("api_key_set")) and same
                key = st.text_input("API key", type="password", key=f"{wk}_key",
                                    placeholder=("stored · leave empty to keep it" if has else
                                                 f'never shown again · or set {p.get("key_env")}' if p.get("needs_key")
                                                 else "optional" if prov in ("litellm", "openai") else "not needed"),
                                    disabled=not p.get("needs_key") and not has and prov not in ("litellm", "openai"))
                if key:
                    out["api_key"] = key.strip()  # a pasted key often ends with a space
                out["effort"] = st.selectbox("Effort", EFFORT, index=EFFORT.index(cfg.get("effort")) if cfg.get("effort")
                                             in EFFORT else 2, key=f"{prefix}_effort",
                                             help="How much reasoning the model may spend per guide")
                out["privilege"] = st.selectbox("Privilege", ["full", "minimal"],
                                                index=1 if cfg.get("privilege") == "minimal" else 0, key=f"{prefix}_priv",
                                                help="minimal: no tools, guides capped at Verify first")
                out["verify_tls"] = st.toggle("Verify TLS", value=cfg.get("verify_tls", True), key=f"{prefix}_tls",
                                              help="Turn off only for a lab gateway you trust; prefer a CA bundle")
            if prov == "azure":
                out["api_version"] = st.text_input("API version", value=cfg.get("api_version") or "", key=f"{prefix}_apiv",
                                                   placeholder="e.g. 2024-10-21")
            ca = st.text_input("CA bundle (optional)", value=cfg.get("ca_bundle") or "", key=f"{prefix}_ca",
                               help="Path to the root CA of a corporate gateway certificate")
            if ca:
                out["ca_bundle"] = ca
            return out

        section_title("Primary model", "tier 1 of the chain", ic="psychology")
        cur = llm.get("current") or {}
        primary = tier_form(cur, "llm_p")
        fbs = list(llm.get("fallbacks") or [])
        fb_out = []
        for i, fb in enumerate(fbs):
            with st.expander(f'Fallback {i + 1}: {fb.get("name") or fb.get("provider")} · {fb.get("model") or ""}',
                             icon=":material/alt_route:"):
                cfg_i = tier_form(fb, f"llm_f{i}")
                drop = st.checkbox("Remove this fallback", key=f"llm_f{i}_drop")
                if not drop:
                    fb_out.append(cfg_i)
                if st.button("Test this fallback", key=f"llm_f{i}_test", icon=":material/network_check:"):
                    try:
                        show_status(client.post("/settings/llm/test", {"config": cfg_i, "tier": i + 1}))
                    except client.ApiError as exc:
                        st.error(exc.detail, icon=":material/error:")
        if llm.get("supports_fallbacks") and st.toggle("Add a fallback tier", key="llm_add"):
            with st.container(key="card_llm_new"):
                fb_out.append(tier_form({}, "llm_new"))
        b1, b2, _ = st.columns([1, 1, 3])
        if b1.button("Test primary", icon=":material/network_check:", width="stretch"):
            try:
                show_status(client.post("/settings/llm/test", {"config": primary}))
            except client.ApiError as exc:
                st.error(exc.detail, icon=":material/error:")
        if b2.button("Save", type="primary", icon=":material/save:", width="stretch"):
            body: dict[str, Any] = {"config": primary}
            if llm.get("supports_fallbacks"):
                body["fallbacks"] = fb_out
            try:
                out = client.call("PUT", "/settings/llm", json=body)
            except client.ApiError as exc:
                st.error(exc.detail, icon=":material/error:")
            else:
                st.success(f'Saved. Active chain: {out.get("active") or "none"}.', icon=":material/check:")
                if out.get("secrets_to_persist"):
                    st.caption(out.get("note") or "Set these secrets permanently:")
                    st.code("\n".join(s.get("powershell") or s.get("env") for s in out["secrets_to_persist"]), language=None)
        st.caption(f"Settings come from {llm.get('origin') or 'the configuration'}. Prompts are masked before any call, "
                   "and every call is listed on the Governance page.")
        st.html(f'<div class="oneline">{icon("info")}A fallback answers only when the tiers before it fail or cool down. '
                'A minimal-privilege tier never uses tools and caps guides at "Verify first".</div>')
