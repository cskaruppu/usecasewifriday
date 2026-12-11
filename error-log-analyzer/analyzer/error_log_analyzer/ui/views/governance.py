import streamlit as st

from error_log_analyzer.ui import client
from error_log_analyzer.ui.components import empty_state, page_header

page_header("Governance", "Users, roles, masking, retention, model calls and the audit log.")
data = client.optional("/admin/governance")
if not data:
    empty_state("admin_panel_settings", "Governance details are not available on this API build yet", "The page fills in as soon as the API serves /admin/governance.")
    st.stop()
