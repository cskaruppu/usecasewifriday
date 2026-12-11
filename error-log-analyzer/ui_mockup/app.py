"""LogSage UI mockup: run with `streamlit run app.py`."""

import streamlit as st

import mock_data as md
from components import inject_css

st.set_page_config(page_title="LogSage", page_icon=":material/troubleshoot:", layout="wide")
inject_css()
st.logo("assets/logo.svg", size="large")

pages = {
    "Operate": [
        st.Page("views/triage.py", title="Live triage", icon=":material/monitoring:", default=True),
        st.Page("views/upload.py", title="Upload and analyze", icon=":material/upload_file:", url_path="upload"),
        st.Page("views/guide.py", title="Resolution guide", icon=":material/fact_check:", url_path="guide"),
        st.Page("views/ask.py", title="Ask the logs", icon=":material/forum:", url_path="ask"),
    ],
    "Improve": [
        st.Page("views/knowledge.py", title="Knowledge", icon=":material/menu_book:", url_path="knowledge"),
        st.Page("views/insights.py", title="Insights", icon=":material/insights:", url_path="insights"),
    ],
    "Settings": [
        st.Page("views/admin.py", title="Admin", icon=":material/admin_panel_settings:", url_path="admin"),
    ],
}
pg = st.navigation(pages)

with st.sidebar:
    st.selectbox("Client", md.CLIENTS, key="client")
    st.selectbox("Application", md.APPS, key="app")
    c1, c2 = st.columns(2)
    c1.selectbox("Environment", md.ENVIRONMENTS, key="env")
    c2.selectbox("Window", md.WINDOWS, key="window")
    st.divider()
    st.markdown(":material/account_circle: **demo.engineer**  \nEngineer (L2) · read-only access")
    st.badge("Mock data", icon=":material/science:", color="violet")

pg.run()
