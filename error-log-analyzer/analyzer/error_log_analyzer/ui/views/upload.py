from pathlib import Path

import pandas as pd
import streamlit as st

from error_log_analyzer.ui import client

ROOT = Path(__file__).resolve().parents[3]
SAMPLES = ROOT / "data" / "sample_logs"

st.title("Upload and analyze")
st.caption("Drop log files from any system (JSON, logfmt, syslog, log4j/Logback, Python logging or plain text). "
           "Format is detected, stack traces are joined, PII is masked before anything is stored or sent to a model.")

files = st.file_uploader("Log files", accept_multiple_files=True,
                         type=["log", "txt", "json", "jsonl", "ndjson", "out", "err"])
c1, c2 = st.columns([2, 1], vertical_alignment="bottom")
service = c1.text_input("Application name (optional)", placeholder="Taken from the log lines or the file name")
samples = sorted(p for p in SAMPLES.glob("*") if p.is_file()) if SAMPLES.exists() else []
use_sample = c2.selectbox("…or try a sample file", ["—"] + [p.name for p in samples]) if samples else "—"

go = st.button("Analyze", type="primary", icon=":material/play_arrow:", disabled=not files and use_sample == "—")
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
            results.append(out)
    st.session_state["upload_results"] = results

for out in st.session_state.get("upload_results", []):
    with st.container(border=True):
        st.markdown(f"#### {out['filename']}")
        m = st.columns(6)
        m[0].metric("Lines", f"{out['lines']:,}", border=True)
        m[1].metric("Events", f"{out['events']:,}", border=True, help="After joining multi-line stack traces")
        m[2].metric("Format", out["format"], border=True)
        m[3].metric("WARN+ analyzed", f"{out['analyzed']:,}", border=True)
        m[4].metric("Error templates", out["templates"], border=True, help=f"{out['new_templates']} not seen before")
        m[5].metric("Values masked", sum(out["masked"].values()), border=True)
        notes = []
        if out["masked"]:
            notes.append("Masked: " + ", ".join(f"{n} {k.lower().replace('_', ' ')}" for k, n in out["masked"].items()))
        if out["multiline_joined"]:
            notes.append(f"{out['multiline_joined']} stack traces joined")
        if out["deployments"]:
            notes.append("Deployments detected: " + ", ".join(f"{d['service']} {d['previous_version']} → {d['version']}"
                                                            for d in out["deployments"]))
        if out["injections"]:
            notes.append(f"⚠ {out['injections']} line(s) with prompt-injection text (treated as data)")
        t = out["timings"]
        notes.append(f"Parse {t['parse_s']:.2f} s · mask + cluster {t.get('mask_cluster_s', 0):.2f} s · "
                     f"guides {t['guides_s']:.2f} s")
        for n in notes:
            st.caption(n)
        if out["clusters"]:
            rows = client.safe(client.get, "/clusters", window=60 * 24 * 365) or []
            mine = [r for r in rows if r["cluster_id"] in out["clusters"]]
            mine.sort(key=lambda r: out["clusters"].index(r["cluster_id"]))
            df = pd.DataFrame([{"Template id": r["cluster_id"], "Severity": r["severity"], "Application": r["service"],
                                "Template (masked)": r["template"], "Events": r["count"], "Category": r["category"],
                                "Confidence": r["confidence"], "Guide": r["guide"]} for r in mine])
            ev = st.dataframe(df, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                              key=f"up_{out['ingest_id']}",
                              column_config={"Template (masked)": st.column_config.TextColumn(width=380),
                                             "Confidence": st.column_config.ProgressColumn(min_value=0, max_value=1,
                                                                                           format="%.2f")})
            st.caption("Guides are written for the top templates by priority. Select a row to open one.")
            if ev.selection.rows:
                st.session_state["cluster"] = df.iloc[ev.selection.rows[0]]["Template id"]
                st.switch_page("views/guide.py")
