import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import empty_state, page_header

page_header("Queues", "Incidents routed by confidence: act now, L2/L3 review and the SME queue.")
data = client.optional("/ops/queues")
if not data:
    empty_state("move_to_inbox", "Queues are not available on this API build yet", "The page fills in as soon as the API serves /ops/queues.")
    st.stop()
