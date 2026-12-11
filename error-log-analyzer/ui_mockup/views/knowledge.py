import streamlit as st

import mock_data as md
from components import sample_data_note

st.title("Knowledge")
st.caption("Search KB articles and runbooks, find clusters with no article, and review drafts built from accepted fixes.")

st.text_input("Search the KB", placeholder="e.g. connection pool exhausted", icon=":material/search:")
st.subheader("KB gap list", anchor=False)
st.dataframe(md.KB_GAPS, hide_index=True, width="stretch",
             column_config={"Events (30 days)": st.column_config.NumberColumn(format="localized")})
st.subheader("Drafts awaiting review", anchor=False)
with st.container(border=True):
    st.markdown("**DRAFT · Deadlock on payment_ledger during settlement batch** · from accepted guide for tpl-0051")
    st.caption("Created Dec 10 by LogSage · 3 engineers accepted the fix · awaiting knowledge manager review")
    st.button("Review draft", icon=":material/rate_review:")
sample_data_note()
