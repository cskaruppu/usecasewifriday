import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import empty_state, page_header

page_header("Operations overview", "Error heatmap, new versus known errors, SLA risk and the top recurring signatures.")
data = client.optional("/ops/overview")
if not data:
    empty_state("dashboard", "The operations overview is not available on this API build yet", "The page fills in as soon as the API serves /ops/overview.")
    st.stop()
