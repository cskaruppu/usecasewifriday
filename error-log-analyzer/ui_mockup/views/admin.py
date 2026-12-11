import streamlit as st

import mock_data as md
from components import sample_data_note

st.title("Admin")
tab1, tab2, tab3, tab4 = st.tabs(["MCP connections", "Users and roles", "Masking rules", "Prompt versions"])
with tab1:
    st.dataframe(md.MCP_CONNECTIONS, hide_index=True, width="stretch")
    st.caption("All client-facing tools are read-only. Tokens live in OpenShift Secrets or OpenBao, never in config files.")
with tab2:
    st.dataframe({"Role": ["Viewer", "Engineer (L1/L2)", "SRE / L3", "Knowledge manager", "Admin"],
                  "Users": [12, 34, 8, 2, 2]}, hide_index=True)
with tab3:
    st.dataframe(md.MASKING_SUMMARY[["Entity", "Placeholder", "Detector"]], hide_index=True, width="stretch")
with tab4:
    st.markdown("`rca_agent` v7 (active) · `classifier_fallback` v3 · `ask_the_logs` v5")
sample_data_note()
