"""Small helpers shared by the mockup pages."""

import streamlit as st

# Chart colors (one series color; status colors always ship with a text label).
SERIES = "#257de0"
INK_SECONDARY = "#666666"
GRID = "#e7e7e7"
BASELINE = "#c2c2c2"

SEVERITY_BADGE = {"P1": "red", "P2": "orange", "P3": "yellow", "P4": "gray"}


def band(score: float) -> tuple[str, str]:
    """Return (label, badge color) for a confidence score."""
    if score >= 0.75:
        return "High", "green"
    if score >= 0.50:
        return "Medium · verify first", "orange"
    return "Low · escalate", "red"


def sample_data_note() -> None:
    st.caption(":material/science: Mockup with synthetic sample data. Values are illustrative.")


def inject_css() -> None:
    st.html(
        """
        <style>
        [data-testid="stMainBlockContainer"] {padding-top: 2.5rem;}
        .log-view {font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 13px;
                   border: 1px solid rgba(11,11,11,.10); border-radius: 8px; overflow: hidden;}
        .log-row {display: grid; grid-template-columns: 44px 104px 56px 108px 1fr; gap: 8px;
                  padding: 4px 10px; border-left: 3px solid transparent; white-space: nowrap;}
        .log-row span:last-child {white-space: normal; overflow-wrap: anywhere;}
        .log-row:nth-child(odd) {background: #fafafa;}
        .log-row.hit {background: #fff4e0; border-left-color: #f18a59;}
        .log-ln {color: #8a8a8a; text-align: right;}
        .lvl-ERROR {color: #b42318; font-weight: 600;}
        .lvl-WARN {color: #9a5b00; font-weight: 600;}
        .lvl-INFO, .lvl-DEBUG {color: #666666;}
        .chip {display: inline-block; font-family: ui-monospace, Consolas, monospace; font-size: 12px;
               padding: 1px 7px; margin: 2px 4px 2px 0; border-radius: 10px; background: #eef4fc; color: #1757ac;}
        .raw-view {font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12.5px;
                   background: #f8f9fb; border: 1px solid rgba(11,11,11,.10); border-radius: 8px;
                   padding: 2px 12px; line-height: 1.6;}
        .raw-line {white-space: pre-wrap; overflow-wrap: anywhere; padding: 6px 0;}
        .raw-line + .raw-line {border-top: 1px dashed #dcdfe4;}
        .mask {background: #fdebdf; color: #a1401b; border-radius: 3px; padding: 0 2px; font-weight: 600;}
        .step-type {display: inline-block; font-size: 12px; font-weight: 600; padding: 1px 8px;
                    border-radius: 10px; margin-right: 6px;}
        .step-diag {background: #e8f1fd; color: #1757ac;}
        .step-change {background: #fdecea; color: #a1281f;}
        </style>
        """
    )
