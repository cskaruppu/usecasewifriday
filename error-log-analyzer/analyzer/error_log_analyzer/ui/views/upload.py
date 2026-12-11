from pathlib import Path

import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import (
    band_chip,
    chip,
    esc,
    kpis,
    notice,
    num,
    page_header,
    service_colors,
    sev_chip,
    svc_label,
    table,
)

ROOT = Path(__file__).resolve().parents[3]
SAMPLES = ROOT / "data" / "sample_logs"
meta = st.session_state["meta"]
colors = service_colors(meta["services"])

page_header("Upload and analyze", "Drop log files from any system: JSON, logfmt, syslog, log4j/Logback, Python logging "
                                  "or plain text. The format is detected, stack traces are joined, and personal data is "
                                  "masked before anything is stored or sent to a model.")

with st.container(key="card_upload"):
    left, right = st.columns([1.6, 1], gap="large", vertical_alignment="top")
    with left:
        files = st.file_uploader("Log files", accept_multiple_files=True,
                                 type=["log", "txt", "json", "jsonl", "ndjson", "out", "err"],
                                 help="Up to 25 MB per file for an interactive upload")
    with right:
        service = st.text_input("Application name (optional)", placeholder="Taken from the log lines or the file name")
        samples = sorted(p for p in SAMPLES.rglob("*.log") if p.is_file()) if SAMPLES.exists() else []
        use_sample = (st.selectbox("…or try a sample file", ["—"] + [p.relative_to(SAMPLES).as_posix() for p in samples])
                      if samples else "—")
        go = st.button("Analyze", type="primary", icon=":material/play_arrow:", width="stretch",
                       disabled=not files and use_sample == "—")
    st.html('<div class="chips" style="margin-top:2px">'
            + "".join(chip(t, "outline", i) for t, i in (("Format auto-detected", "auto_awesome"),
                                                         ("Stack traces joined", "segment"),
                                                         ("PII masked before storage", "shield"),
                                                         ("Nothing is sent to a log platform", "cloud_off"))) + "</div>")

if go:
    inputs = [(f.name, f.getvalue().decode("utf-8", errors="replace")) for f in files or []]
    if use_sample != "—":
        inputs.append((use_sample, (SAMPLES / use_sample).read_text(encoding="utf-8", errors="replace")))
    results = []
    for name, text in inputs:
        with st.spinner(f"Analyzing {name}…"):
            out = client.safe(client.post, "/analyze/upload", {"filename": name, "text": text,
                                                               "service": service or None})
        if out:
            if out.get("duplicate"):  # kept so "Analyze again" can resend it with force
                out["_retry"] = {"filename": name, "text": text, "service": service or None}
            results.append(out)
    st.session_state["upload_results"] = results

for idx, out in enumerate(st.session_state.get("upload_results", [])):
    masked = out.get("masked") or {}
    st.html(f'<div class="card-h" style="margin:22px 0 8px 0"><span class="t" style="font-size:15.5px">'
            f'<span class="ms">description</span>{esc(out.get("filename"))}</span>'
            f'<span class="s">ingest <span class="mono">{esc(out.get("ingest_id"))}</span></span>'
            f'<span class="r">{chip(str(out.get("format")), "accent", "data_object", title="Detected format")}</span></div>')
    if out.get("duplicate"):
        d1, d2 = st.columns([5, 1], vertical_alignment="center")
        with d1:
            notice("deploy", "content_copy", "<b>Already analyzed.</b> " + esc(out.get("note") or "This exact content was "
                   "uploaded before.") + " Showing the earlier result; nothing was ingested again.")
        if out.get("_retry") and d2.button("Analyze again", key=f"again_{idx}", icon=":material/replay:", width="stretch",
                                           help="Ingest and analyze this file again anyway"):
            with st.spinner(f"Analyzing {out.get('filename')} again…"):
                again = client.safe(client.post, "/analyze/upload", {**out["_retry"], "force": True})
            if again:
                st.session_state["upload_results"][idx] = again
                st.rerun()
    t = out.get("timings") or {}
    total_s = sum(float(t.get(k) or 0) for k in ("parse_s", "mask_cluster_s", "guides_s"))
    kpis([
        {"label": "Lines", "icon": "notes", "value": num(out.get("lines")), "context": f"read in {total_s:.1f} s"},
        {"label": "Events", "icon": "segment", "value": num(out.get("events")),
         "context": f"{num(out.get('multiline_joined'))} stack traces joined"},
        {"label": "WARN+ analyzed", "icon": "filter_alt", "value": num(out.get("analyzed")), "context": "INFO and below skipped"},
        {"label": "Error templates", "icon": "category", "value": num(out.get("templates")),
         "context": f"{num(out.get('new_templates'))} not seen before", "attn": bool(out.get("new_templates"))},
        {"label": "Values masked", "icon": "shield", "value": num(sum(masked.values())),
         "context": ", ".join(f"{n} {k.lower().replace('_', ' ')}" for k, n in masked.items()) or "nothing to mask"},
    ])
    notes = []
    for dep in out.get("deployments") or []:
        notes.append(chip(f"Deployment detected: {dep['service']} {dep.get('previous_version')} → {dep['version']}",
                          "accent", "rocket_launch"))
    if out.get("injections"):
        notes.append(chip(f"{out['injections']} line(s) with prompt-injection text, treated as data", "critical", "gpp_maybe"))
    notes.append(chip(f"Parse {float(t.get('parse_s') or 0):.2f} s · mask + cluster {float(t.get('mask_cluster_s') or 0):.2f} s"
                      f" · guides {float(t.get('guides_s') or 0):.2f} s", "neutral", "timer"))
    st.html(f'<div class="chips" style="margin:10px 0 12px 0">{"".join(notes)}</div>')
    if out.get("clusters"):
        rows = client.safe(client.get, "/clusters", window=60 * 24 * 365) or []
        mine = [r for r in rows if r["cluster_id"] in out["clusters"]]
        mine.sort(key=lambda r: out["clusters"].index(r["cluster_id"]))
        data = [{
            "id": r["cluster_id"],
            "Severity": sev_chip(r.get("severity")),
            "Template": f'<div class="tpl">{esc(r["template"])}</div><div class="tpl-meta"><span class="mono">'
                        f'{esc(r["cluster_id"])}</span>{svc_label(r["service"], colors)}</div>',
            "Events": num(r.get("count")),
            "Category": esc(r.get("category") or "Unclassified"),
            "Confidence": band_chip(r.get("band"), r.get("confidence"), short=True) if r.get("confidence") is not None
            else band_chip(None),
        } for r in mine]
        clicked = table([("Severity", "nowrap"), ("Template", ""), ("Events", "num"), ("Category", "wrap"),
                         ("Confidence", "nowrap")], data, key=f"up_{out['ingest_id']}", row_id="id",
                        caption="Guides are written for the top templates by priority. Select a row to open one.")
        if clicked:
            st.session_state["cluster"] = clicked
            st.switch_page("views/guide.py")
