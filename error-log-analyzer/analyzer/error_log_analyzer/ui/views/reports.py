import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import empty_state, page_header

page_header("Reports", "Shift handover and service health reports, written from the analyzed incidents.")
data = client.optional("/reports/handover")
if not data:
    empty_state("summarize", "Reports are not available on this API build yet", "The page fills in as soon as the API serves /reports/handover.")
    st.stop()
