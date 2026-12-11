"""Shared UI pieces: colours, badges, the log viewer and charts."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

# Chart colours (validated categorical palette, fixed order; colour follows the service, not its rank)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INK = "#191919"
INK_SECONDARY = "#666666"
GRID = "#e7e7e7"
BASELINE = "#c2c2c2"

SEVERITY_BADGE = {"P1": "red", "P2": "orange", "P3": "yellow", "P4": "gray"}
BAND_LABEL = {"high": ("High", "green"), "medium": ("Medium · verify first", "orange"), "low": ("Low · escalate", "red")}
PLATFORM_LABEL = {"file": "File", "splunk": "Splunk", "elasticsearch": "Elastic", "opensearch": "OpenSearch",
                  "loki": "Loki", "servicenow": "ServiceNow", "http": "HTTP API", "mcp": "MCP", "upload": "Upload"}


def service_colors(services: list[str]) -> dict[str, str]:
    """Stable colour per service: the order comes from the full service list, never from the current filter."""
    return {s: SERIES[i % len(SERIES)] for i, s in enumerate(sorted(services))}


def band(band_key: str | None) -> tuple[str, str]:
    return BAND_LABEL.get(band_key or "", ("Analyzing", "gray"))


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def hhmm(value: str | None, seconds: bool = False) -> str:
    ts = parse_ts(value)
    return "" if ts is None else ts.strftime("%H:%M:%S" if seconds else "%H:%M")


def chips(items: list[str]) -> str:
    return "".join(f'<span class="chip">{html.escape(str(i))}</span>' for i in items if i)


def inject_css() -> None:
    st.html(
        """
        <style>
        [data-testid="stMainBlockContainer"] {padding-top: 2.2rem;}
        .log-view {font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12.5px;
                   border: 1px solid rgba(11,11,11,.10); border-radius: 8px; overflow: hidden;}
        .log-row {display: grid; grid-template-columns: 70px 50px 118px 1fr; gap: 8px;
                  padding: 4px 10px; border-left: 3px solid transparent;}
        .log-row span:last-child {white-space: pre-wrap; overflow-wrap: anywhere;}
        .log-row:nth-child(odd) {background: #fafafa;}
        .log-row.own {background: #f3f7fd;}
        .log-row.hit {background: #fff4e0; border-left-color: #f18a59;}
        .log-id {color: #8a8a8a; font-size: 11px;}
        .lvl-ERROR, .lvl-FATAL {color: #b42318; font-weight: 600;}
        .lvl-WARN {color: #9a5b00; font-weight: 600;}
        .lvl-INFO, .lvl-DEBUG, .lvl-TRACE {color: #666666;}
        .stack {color: #555; font-size: 11.5px;}
        .chip {display: inline-block; font-family: ui-monospace, Consolas, monospace; font-size: 12px;
               padding: 1px 7px; margin: 2px 4px 2px 0; border-radius: 10px; background: #eef4fc; color: #1757ac;}
        .step {padding: 7px 0; border-bottom: 1px solid #eee;}
        .step-type {display: inline-block; font-size: 12px; font-weight: 600; padding: 1px 8px;
                    border-radius: 10px; margin-right: 6px;}
        .step-diag {background: #e8f1fd; color: #1757ac;}
        .step-change {background: #fdecea; color: #a1281f;}
        .hop-row {display: flex; flex-wrap: wrap; align-items: stretch; gap: 6px;}
        .hop {border: 1px solid rgba(11,11,11,.12); border-radius: 8px; padding: 8px 10px; min-width: 150px;
              background: #fff;}
        .hop.origin {border-color: #f18a59; background: #fff7f0;}
        .hop .svc {font-weight: 600;}
        .hop .meta {color: #666; font-size: 12px;}
        .hop-arrow {align-self: center; color: #8a8a8a; font-size: 18px;}
        .query {font-family: ui-monospace, Consolas, monospace; font-size: 12px; background: #f6f8fa;
                border-radius: 6px; padding: 6px 8px; white-space: pre-wrap; overflow-wrap: anywhere;}
        </style>
        """
    )


def log_view(lines: list[dict[str, Any]], cited: bool = True) -> None:
    rows = []
    for ln in lines:
        cls = "hit" if cited and ln.get("cited") else ("own" if ln.get("own") else "")
        msg = html.escape(ln["message"])
        if ln.get("stack"):
            stack = "\n".join(ln["stack"].splitlines()[:6])
            msg += f'\n<span class="stack">{html.escape(stack)}</span>'
        rows.append(f'<div class="log-row {cls}"><span>{hhmm(ln["ts"], True)}<br><span class="log-id">'
                    f'{html.escape(ln["id"] or "")}</span></span><span class="lvl-{ln["level"]}">{ln["level"]}</span>'
                    f'<span>{html.escape(ln["service"])}</span><span>{msg}</span></div>')
    st.html(f'<div class="log-view">{"".join(rows)}</div>')


def _x(title: str | None = None) -> alt.X:
    return alt.X("time:T", title=title, scale=alt.Scale(type="utc"),
                 axis=alt.Axis(format="%H:%M", grid=False, domainColor=BASELINE, tickColor=BASELINE,
                               labelColor=INK_SECONDARY))


def error_rate_chart(timeline: dict[str, Any], colors: dict[str, str], height: int = 200) -> alt.LayerChart | None:
    """Errors per minute by service, with deploy markers, end-of-line labels and a hover crosshair."""
    pts = pd.DataFrame(timeline["points"])
    if pts.empty:
        return None
    pts["time"] = pd.to_datetime(pts["time"], utc=True)
    # fill missing minutes with zero so lines drop to the baseline instead of interpolating across gaps
    full = pd.date_range(pd.to_datetime(timeline["start"], utc=True).ceil("min"),
                         pd.to_datetime(timeline["end"], utc=True).floor("min"), freq="min")
    services = sorted(pts["service"].unique())
    grid = pd.MultiIndex.from_product([full, services], names=["time", "service"])
    pts = pts.set_index(["time", "service"]).reindex(grid, fill_value=0).reset_index()
    domain = [s for s in colors if s in services] or services
    color = alt.Color("service:N", title="Service", scale=alt.Scale(domain=domain, range=[colors.get(s, SERIES[0])
                                                                                          for s in domain]),
                      legend=alt.Legend(orient="top", direction="horizontal", labelColor=INK, titleColor=INK_SECONDARY))
    y = alt.Y("errors:Q", title="Errors / min", axis=alt.Axis(gridColor=GRID, domain=False, ticks=False,
                                                              labelColor=INK_SECONDARY, titleColor=INK_SECONDARY,
                                                              tickCount=4))
    base = alt.Chart(pts).encode(x=_x(), y=y, color=color)
    lines = base.mark_line(strokeWidth=2, interpolate="monotone")
    last = pts[pts["time"] == pts["time"].max()]
    labels = alt.Chart(last).mark_text(align="left", dx=6, fontSize=11, color=INK_SECONDARY).encode(
        x=_x(), y=y, text="service:N")
    hover = alt.selection_point(nearest=True, on="pointerover", fields=["time"], empty=False)
    wide = pts.pivot_table(index="time", columns="service", values="errors", fill_value=0).reset_index()
    tips = [alt.Tooltip("time:T", title="Minute", format="%H:%M", formatType="utc")] + [
        alt.Tooltip(f"{s}:Q", title=s) for s in services]
    hit = alt.Chart(wide).mark_rule(strokeWidth=14, opacity=0).encode(x=_x(), tooltip=tips).add_params(hover)
    cross = alt.Chart(wide).mark_rule(color=BASELINE).encode(x=_x()).transform_filter(hover)
    dots = base.mark_point(filled=True, size=55, stroke="white", strokeWidth=1.5).transform_filter(hover)
    layers = [lines, labels, cross, dots, hit]
    deps = pd.DataFrame(timeline.get("deployments", []))
    if not deps.empty:
        deps["time"] = pd.to_datetime(deps["time"], utc=True)
        deps["label"] = deps.apply(lambda r: f"{r['service']} {r['version']} · {r['time']:%H:%M}", axis=1)
        rule = alt.Chart(deps).mark_rule(color=INK_SECONDARY, strokeDash=[4, 3]).encode(x=_x())
        text = alt.Chart(deps).mark_text(align="right", dx=-6, dy=4, baseline="top", color=INK_SECONDARY,
                                         fontSize=11).encode(x=_x(), y=alt.value(0), text="label:N")
        layers = [rule, text] + layers
    return alt.layer(*layers).properties(height=height).configure_view(strokeWidth=0)


def bar_chart(df: pd.DataFrame, x: str, y: str, title_x: str, height: int | None = None,
              fmt: str = ",.0f") -> alt.LayerChart:
    """Single-series horizontal bars with value labels (no legend for one series)."""
    height = height or 28 * len(df) + 10
    base = alt.Chart(df).encode(
        y=alt.Y(f"{y}:N", sort="-x", title=None, axis=alt.Axis(labelColor=INK, domain=False, ticks=False,
                                                                labelLimit=260)),
        x=alt.X(f"{x}:Q", title=title_x, axis=alt.Axis(gridColor=GRID, domain=False, ticks=False,
                                                        labelColor=INK_SECONDARY, titleColor=INK_SECONDARY,
                                                        tickCount=4)),
        tooltip=[alt.Tooltip(f"{y}:N", title=y), alt.Tooltip(f"{x}:Q", title=title_x, format=fmt)])
    bars = base.mark_bar(color=SERIES[0], cornerRadiusEnd=4, size=14)
    text = base.mark_text(align="left", dx=4, color=INK_SECONDARY, fontSize=11).encode(
        text=alt.Text(f"{x}:Q", format=fmt))
    return (bars + text).properties(height=height).configure_view(strokeWidth=0)
