import gzip
import html
import json
import re

import streamlit as st

import mock_data as md
from components import sample_data_note

st.title("Upload and analyze")
st.caption("Drop a log file, check the detected format and masked fields, then run the analysis. "
           "Original values never leave the client's log platform.")

# A light version of format detection and masking, so a real file also gives a useful preview.
MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<EMAIL>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"(?i)bearer\s+[\w\-.=]+"), "Bearer <TOKEN>"),
    (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "<CREDIT_CARD>"),
]


def mask(line: str) -> tuple[str, int]:
    hits = 0
    for pattern, placeholder in MASKS:
        line, n = pattern.subn(placeholder, line)
        hits += n
    return line, hits


PLACEHOLDER = re.compile(r"&lt;[A-Z_]+&gt;")


def masked_view(lines: list[str]) -> None:
    """Show masked log lines with the placeholders highlighted."""
    def highlight(line: str) -> str:
        escaped = PLACEHOLDER.sub(lambda m: f'<span class="mask">{m.group(0)}</span>', html.escape(line))
        return f'<div class="raw-line">{escaped}</div>'

    st.html(f'<div class="raw-view">{"".join(highlight(ln) for ln in lines)}</div>')


def detect(lines: list[str]) -> str:
    sample = [ln for ln in lines[:50] if ln.strip()]
    if sample and all(ln.lstrip().startswith("{") for ln in sample):
        try:
            json.loads(sample[0])
            return "JSON lines"
        except ValueError:
            pass
    if sample and sum(bool(re.search(r"\b\w+=\S+", ln)) for ln in sample) > len(sample) * 0.8:
        return "logfmt"
    if sample and sum(bool(re.match(r"^<\d+>|^\w{3}\s+\d+\s\d\d:\d\d", ln)) for ln in sample) > len(sample) * 0.8:
        return "syslog"
    return "Plain text"


left, right = st.columns([2, 3], gap="large")
with left:
    uploaded = st.file_uploader("Log file", type=["log", "txt", "json", "gz"],
                                help="Up to 200 MB. .gz files are decompressed in memory.")
    use_sample = st.toggle("Use the synthetic sample file", value=uploaded is None)
    st.selectbox("Application (if not detected)", ["Auto-detect"] + md.APPS)
    st.button("Run analysis", type="primary", icon=":material/play_arrow:", width="stretch")
    with st.container(border=True):
        st.markdown("**Recent analyses**")
        for name, when, n in [("order-service_uat_2026-12-10.log", "Yesterday 17:42", "38 clusters"),
                              ("auth-gateway_prod_2026-12-09.logfmt", "Dec 9, 09:15", "12 clusters"),
                              ("payments-api_sit_2026-12-08.json.gz", "Dec 8, 16:03", "51 clusters")]:
            st.markdown(f":material/history: {name}  \n:gray[{when} · {n}]")

with right:
    if uploaded is not None and not use_sample:
        raw = uploaded.getvalue()
        if uploaded.name.endswith(".gz"):
            raw = gzip.decompress(raw)
        lines = raw.decode("utf-8", errors="replace").splitlines()
        masked = [mask(ln) for ln in lines[:2000]]
        replaced = sum(h for _, h in masked)
        c = st.columns(3)
        c[0].metric("Lines", f"{len(lines):,}", border=True)
        c[1].metric("Detected format", detect(lines), border=True)
        c[2].metric("Values masked (first 2,000 lines)", f"{replaced:,}", border=True)
        st.markdown("**Masked preview**")
        masked_view([m for m, _ in masked[:12]] or ["(empty file)"])
    else:
        f = md.SAMPLE_FILE
        st.markdown(f":material/description: **{f['name']}** · {f['size']}")
        with st.container(horizontal=True):
            st.badge(f"Format: {f['format']}", icon=":material/data_object:", color="blue")
            st.badge(f["app_guess"], icon=":material/apps:", color="gray")
            st.badge(f["time_range"], icon=":material/schedule:", color="gray")
        c = st.columns(3)
        c[0].metric("Lines", f"{f['lines']:,}", border=True)
        c[1].metric("Stack traces joined", f"{f['multiline_joined']:,}", border=True)
        c[2].metric("Templates", f"{f['templates']}", border=True)

        tab_raw, tab_parsed, tab_mask = st.tabs(["Masked preview", "Parsed schema", "Masking summary"])
        with tab_raw:
            masked_view(md.SAMPLE_RAW_MASKED.splitlines())
            st.caption("Highlighted values were replaced before anything reaches the LLM, the vector store or the screen.")
        with tab_parsed:
            st.dataframe(md.PARSED_PREVIEW, hide_index=True, width="stretch")
            st.caption("Fields follow the OpenTelemetry log data model: timestamp, severity, service, trace ID, body.")
        with tab_mask:
            st.dataframe(md.MASKING_SUMMARY, hide_index=True, width="stretch",
                         column_config={"Replaced": st.column_config.NumberColumn(format="localized")})

        with st.status("Analysis complete in 20.0 s", state="complete", expanded=True):
            for stage, detail, secs in md.PIPELINE_STAGES:
                st.markdown(f":material/check_circle: **{stage}** · {detail} · `{secs}`")
        if st.button("Open triage board", icon=":material/arrow_forward:"):
            st.switch_page("views/triage.py")

sample_data_note()
