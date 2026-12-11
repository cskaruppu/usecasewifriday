"""Design system for the UI: tokens, CSS, primitives, the guide's signature panels and charts.

Everything visual lives here so the pages stay short and consistent:

* Tokens (``T``): neutral "paper" surfaces, one cobalt accent, three text inks, hairline borders,
  radii, spacing and two shadow levels. The status colours (P1-P4, confidence bands) are reserved
  and always shown with an icon and a label, never colour alone.
* Type: Inter for the UI and JetBrains Mono for log lines and ids. Both are bundled in
  ``ui/static/fonts`` (SIL OFL, licence files next to them) and served by Streamlit's static file
  server, so the console works fully offline. The theme in ``.streamlit/config.toml`` registers them.
* Charts: the validated categorical palette in fixed order; colour follows the service (its index in
  the sorted list of all services), never its rank.

All dynamic text is HTML-escaped before it is placed in markup: log lines are untrusted data.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Iterable

import altair as alt
import pandas as pd
import streamlit as st

# ---------------------------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------------------------

T = {
    # surfaces (warm "paper" neutrals; charts sit on pure white cards)
    "canvas": "#f5f4f0", "surface": "#ffffff", "surface_2": "#faf9f6", "sunken": "#f0eee8",
    "line": "#e4e1d9", "line_strong": "#d2cec4",
    # text inks (all >= 4.5:1 on canvas and surface)
    "ink": "#1b1a17", "ink_2": "#55524a", "ink_3": "#736f66",
    # one brand accent: cobalt
    "accent_50": "#eef1fd", "accent_100": "#dde4fb", "accent_200": "#bccaf6", "accent_400": "#5f78e3",
    "accent": "#2d47c2", "accent_700": "#24399f", "accent_800": "#1c2c7a",
    # application shell (sidebar)
    "shell": "#15171d", "shell_2": "#1f222a", "shell_line": "#2c303b", "shell_ink": "#e6e8ee",
    "shell_ink_2": "#9aa1b2", "shell_accent": "#8ea2ff",
    # radii, shadows
    "r_xs": "4px", "r_sm": "6px", "r_md": "8px", "r_lg": "12px",
    "shadow_1": "0 1px 2px rgba(27,26,23,.05), 0 0 0 1px rgba(27,26,23,.02)",
    "shadow_2": "0 6px 20px rgba(27,26,23,.08), 0 1px 3px rgba(27,26,23,.06)",
}
SPACE = [0, 4, 8, 12, 16, 20, 24, 32, 40]  # 4 px grid

# Chart colours (validated categorical palette, fixed order; colour follows the service, not its rank)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INK = "#191919"            # chart primary ink (validated chart chrome)
INK_SECONDARY = "#666666"  # axis ticks, titles, legend
GRID = "#e7e7e7"
BASELINE = "#c2c2c2"
WASH = "#f3f2ee"           # neutral band behind a chart region (before / after)

# Reserved status colours (never used for a series) and their tinted chip treatments
STATUS = {"critical": "#dc3c3d", "serious": "#f18a59", "warning": "#fbb315", "good": "#0aac23"}
TONES = {  # tone -> (background, border, ink)
    "critical": ("#fdecec", "#f4c4c4", "#a12626"),
    "serious": ("#fdf0e8", "#f5cfb9", "#9a4316"),
    "warning": ("#fdf5dc", "#efd995", "#7a5a00"),
    "good": ("#e8f6ea", "#bfe3c5", "#1d6b2a"),
    "accent": ("#eef1fd", "#cdd6f8", "#24399f"),
    "neutral": ("#f0efeb", "#dedbd2", "#55524a"),
    "outline": ("#ffffff", "#d2cec4", "#55524a"),
}

SEVERITY = {  # severity -> (tone, icon, meaning)
    "P1": ("critical", "e911_emergency", "Critical"),
    "P2": ("serious", "warning", "High"),
    "P3": ("warning", "report", "Moderate"),
    "P4": ("neutral", "keyboard_double_arrow_down", "Low"),
}
BANDS = {  # band -> (tone, icon, label)
    "high": ("good", "verified", "High"),
    "medium": ("warning", "rule", "Verify first"),
    "low": ("critical", "outgoing_mail", "Escalate"),
}
GUIDE_STATUS = {"Guide ready": "high", "Verify first": "medium", "Escalated": "low"}
BAND_LABEL = {"high": ("High", "green"), "medium": ("Medium · verify first", "orange"), "low": ("Low · escalate", "red")}
PLATFORM_LABEL = {"file": "File", "splunk": "Splunk", "elasticsearch": "Elastic", "opensearch": "OpenSearch",
                  "loki": "Loki", "servicenow": "ServiceNow", "http": "HTTP API", "mcp": "MCP", "upload": "Upload",
                  "local": "Local files"}
ROLE_LABEL = {"viewer": "Viewer", "engineer": "Support engineer", "sre": "SRE", "knowledge_manager": "Knowledge manager",
              "admin": "Administrator"}

FONT_UI = "Inter, 'Segoe UI', system-ui, -apple-system, sans-serif"
FONT_MONO = "'JetBrains Mono', ui-monospace, Consolas, 'SFMono-Regular', monospace"


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------

def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def service_colors(services: list[str]) -> dict[str, str]:
    """Stable colour per service: the order comes from the full service list, never from the current filter."""
    return {s: SERIES[i % len(SERIES)] for i, s in enumerate(sorted(services))}


def band(band_key: str | None) -> tuple[str, str]:
    return BAND_LABEL.get(band_key or "", ("Analyzing", "gray"))


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def hhmm(value: str | None, seconds: bool = False) -> str:
    ts = parse_ts(value)
    return "" if ts is None else ts.strftime("%H:%M:%S" if seconds else "%H:%M")


def num(value: Any, digits: int = 0) -> str:
    """Thousands separators; '–' for missing."""
    if value is None:
        return "–"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return esc(value)


def compact(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "–"
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e4, "K")):
        if abs(v) >= div:
            return f"{v / div:.1f}{suffix}".replace(".0", "")
    return f"{v:,.0f}" if v == int(v) else f"{v:,.1f}"


def icon(name: str, cls: str = "", title: str | None = None) -> str:
    """A Material Symbols glyph (the font ships with Streamlit, so it works offline)."""
    t = f' title="{esc(title)}"' if title else ""
    return f'<span class="ms {cls}" aria-hidden="true"{t}>{esc(name)}</span>'


def chip(label: str, tone: str = "neutral", ic: str | None = None, title: str | None = None,
         mono: bool = False, cls: str = "") -> str:
    t = f' title="{esc(title)}"' if title else ""
    return (f'<span class="chip tone-{tone}{" mono" if mono else ""} {cls}"{t}>'
            f'{icon(ic) if ic else ""}<span>{esc(label)}</span></span>')


def sev_chip(sev: str | None, with_meaning: bool = False) -> str:
    sev = sev or "P4"
    tone, ic, meaning = SEVERITY.get(sev, SEVERITY["P4"])
    label = f"{sev} · {meaning}" if with_meaning else sev
    return chip(label, tone, ic, title=f"Severity {sev} ({meaning.lower()})", cls="sev")


def band_chip(band_key: str | None, score: float | None = None, short: bool = False) -> str:
    if band_key not in BANDS:
        return chip("Analyzing", "neutral", "hourglass_empty")
    tone, ic, label = BANDS[band_key]
    if short:
        label = {"high": "High", "medium": "Medium", "low": "Low"}[band_key]
    text = f"{score:.2f} · {label}" if score is not None else label
    return chip(text, tone, ic, title=f"Confidence band: {BANDS[band_key][2]}")


def platform_badge(kind: str | None) -> str:
    """Neutral text badge for a log platform (no vendor logos, no vendor colours)."""
    if not kind:
        return ""
    label = PLATFORM_LABEL.get(kind, kind)
    return f'<span class="pbadge">{esc(label)}</span>'


def svc_label(service: str, colors: dict[str, str] | None = None) -> str:
    """Service name with a small key in its series colour (text stays in the text ink)."""
    c = (colors or {}).get(service)
    key = f'<i class="skey" style="background:{c}"></i>' if c else ""
    return f'<span class="svc">{key}{esc(service)}</span>'


def initials(name: str) -> str:
    parts = [p for p in re.split(r"[\s(]+", name or "") if p and p[0].isalpha()]
    return (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper() if parts else "?"


# ---------------------------------------------------------------------------------------------
# Citations: the evidence chain
# ---------------------------------------------------------------------------------------------

_CITE_KIND = (  # (regex, kind, icon)
    (re.compile(r"^log:\d+$"), "log", "notes"),
    (re.compile(r"^KB-[\w-]+$"), "kb", "menu_book"),
    (re.compile(r"^RB-[\w-]+$"), "rb", "assignment_return"),
    (re.compile(r"^INC-?\w+$"), "inc", "history"),
    (re.compile(r"^deploy:.+$"), "deploy", "rocket_launch"),
)
_ID = r"(?:log:\d+|KB-[\w-]+|RB-[\w-]+|INC-?\d+|CHG-?\d+|deploy:[^\],\s]+)"
_CITE_GROUP = re.compile(r"\[\s*(" + _ID + r"(?:\s*[,;]\s*" + _ID + r")*)\s*\]")
_CITE_BARE = re.compile(r"(?<![\w:/@-])(log:\d+|KB-\d{3,5}|RB-\d{2,4}|INC-?\d{4,7})(?![\w-])")


def cite_kind(cid: str) -> tuple[str, str]:
    for rx, kind, ic in _CITE_KIND:
        if rx.match(cid):
            return kind, ic
    return "other", "link"


def anchor_id(cid: str) -> str:
    return "ev-" + re.sub(r"[^a-zA-Z0-9_-]", "-", cid)


def cite_chip(cid: str | None, targets: set[str] | None = None) -> str:
    """A citation chip. Log citations whose line is in the excerpt link to it (and it lights up)."""
    if not cid:
        return ""
    kind, ic = cite_kind(cid)
    label = cid.replace("deploy:", "deploy ") if kind == "deploy" else cid
    if targets is not None and cid in targets:
        return (f'<a class="cite cite-{kind} linked" href="#{anchor_id(cid)}" title="Show {esc(cid)} in the log excerpt">'
                f'{icon(ic)}<span>{esc(label)}</span>{icon("south", "go")}</a>')
    title = {"log": "Log line (not in the excerpt shown)", "kb": "Knowledge base article", "rb": "Runbook",
             "inc": "Resolved incident", "deploy": "Deployment"}.get(kind, "Source")
    return f'<span class="cite cite-{kind}" title="{esc(title)}">{icon(ic)}<span>{esc(label)}</span></span>'


def cites(ids: Iterable[str | None], targets: set[str] | None = None) -> str:
    seen, out = set(), []
    for i in ids:
        if i and i not in seen:
            seen.add(i)
            out.append(cite_chip(i, targets))
    return f'<span class="cites">{"".join(out)}</span>' if out else ""


def _plain(segment: str, targets: set[str] | None, bare: bool) -> str:
    out = []
    for piece in re.split(r"(`[^`]{1,200}`)", segment):
        if len(piece) > 1 and piece.startswith("`") and piece.endswith("`"):
            out.append(f"<code>{esc(piece[1:-1])}</code>")
        else:
            e = esc(piece)
            out.append(_CITE_BARE.sub(lambda m: cite_chip(m.group(1), targets), e) if bare else e)
    return "".join(out)


def rich(text: str | None, targets: set[str] | None = None, bare: bool = True) -> str:
    """Escape text, render `code`, and turn citation ids into chips: bracket groups such as
    "[KB-0213, log:118]" and (with ``bare``) ids written inline, such as "see KB-0204" or "line log:15338"."""
    if not text:
        return ""
    out, pos = [], 0
    for m in _CITE_GROUP.finditer(text):
        out.append(_plain(text[pos:m.start()], targets, bare))
        out.append(cites(re.split(r"\s*[,;]\s*", m.group(1)), targets))
        pos = m.end()
    out.append(_plain(text[pos:], targets, bare))
    return "".join(out)


def cited_ids(text: str | None) -> list[str]:
    ids: list[str] = []
    for m in _CITE_GROUP.finditer(text or ""):
        ids += re.split(r"\s*[,;]\s*", m.group(1))
    ids += [m.group(1) for m in _CITE_BARE.finditer(_CITE_GROUP.sub("", text or ""))]
    return ids


# ---------------------------------------------------------------------------------------------
# CSS
# ---------------------------------------------------------------------------------------------

def _root_vars() -> str:
    return ";".join(f"--{k.replace('_', '-')}:{v}" for k, v in T.items())


CSS = """
:root{%(vars)s;--font-ui:%(font_ui)s;--font-mono:%(font_mono)s}
/* ---------- base ---------- */
html, body, .stApp {font-feature-settings: "cv05","cv08";}
.stApp {background: var(--canvas);}
[data-testid="stHeader"] {background: transparent; height: 2.6rem;}
[data-testid="stDecoration"], [data-testid="stMainMenu"], [data-testid="stToolbarActions"] {display: none !important;}
[data-testid="stMainBlockContainer"] {padding: 1.1rem 2.2rem 4rem 2.2rem; max-width: 1480px;}
[data-testid="stAppViewBlockContainer"] {padding-top: 1rem;}
p, li {line-height: 1.55;}
code {font-family: var(--font-mono); font-size: .88em; background: var(--sunken); color: var(--ink);
      padding: .08em .35em; border-radius: 4px;}
h1, h2, h3, h4 {letter-spacing: -0.012em;}
.ms {font-family: 'Material Symbols Rounded'; font-weight: normal; font-style: normal; font-size: 16px; line-height: 1;
     display: inline-block; vertical-align: -3px; letter-spacing: normal; text-transform: none; white-space: nowrap;
     direction: ltr; -webkit-font-feature-settings: 'liga'; font-feature-settings: 'liga'; -webkit-font-smoothing: antialiased;
     font-variation-settings: 'FILL' 0, 'wght' 400, 'GRAD' 0, 'opsz' 20;}
.ms.fill {font-variation-settings: 'FILL' 1, 'wght' 400, 'GRAD' 0, 'opsz' 20;}
.mono, .tnum {font-variant-numeric: tabular-nums;}
.mono {font-family: var(--font-mono); font-size: 12px; letter-spacing: -0.01em;}
.muted {color: var(--ink-3);}
.ink2 {color: var(--ink-2);}
/* Streamlit bordered containers become cards */
[data-testid="stVerticalBlock"][class*="st-key-card"], div[class*="st-key-card"] {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); box-shadow: var(--shadow-1);
  padding: 16px 18px;}
[data-testid="stLayoutWrapper"] > [data-testid="stVerticalBlock"][style*="border"],
div[data-testid="stVerticalBlockBorderWrapper"] {background: var(--surface); border-color: var(--line) !important;
  border-radius: var(--r-md) !important; box-shadow: var(--shadow-1);}
/* ---------- widgets ---------- */
[data-testid="stBaseButton-primary"] {background: var(--accent); border-color: var(--accent); font-weight: 600;
  box-shadow: 0 1px 0 rgba(255,255,255,.12) inset, 0 1px 2px rgba(28,44,122,.25);}
[data-testid="stBaseButton-primary"]:hover {background: var(--accent-700); border-color: var(--accent-700);}
[data-testid="stBaseButton-secondary"], [data-testid="stPopoverButton"] {background: var(--surface); font-weight: 500;
  border-color: var(--line-strong); box-shadow: 0 1px 1px rgba(27,26,23,.04);}
[data-testid="stBaseButton-secondary"]:hover, [data-testid="stPopoverButton"]:hover {border-color: var(--accent);
  color: var(--accent); background: var(--surface);}
[data-testid="stPopoverButton"][kind="primary"] {background: var(--accent); border-color: var(--accent); color: #fff;
  font-weight: 600; box-shadow: 0 1px 0 rgba(255,255,255,.12) inset, 0 1px 2px rgba(28,44,122,.25);}
[data-testid="stPopoverButton"][kind="primary"]:hover {background: var(--accent-700); border-color: var(--accent-700);
  color: #fff;}
[data-testid="stWidgetLabel"] p {font-size: 12.5px; font-weight: 600; color: var(--ink-2);}
[data-testid="stExpander"] details {background: var(--surface); border-color: var(--line); border-radius: var(--r-md);}
[data-testid="stExpander"] summary p {font-weight: 600;}
[data-testid="stAlert"] {border-radius: var(--r-md);}
[data-testid="stCaptionContainer"] {color: var(--ink-3);}
[data-testid="stFileUploaderDropzone"] {background: var(--surface); border: 1.5px dashed var(--line-strong);
  border-radius: var(--r-md); padding: 22px;}
[data-testid="stDataFrame"] {border: 1px solid var(--line); border-radius: var(--r-md); overflow: hidden; background: var(--surface);}
[data-testid="stChatMessage"] {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md);
  padding: 14px 16px; box-shadow: var(--shadow-1);}
[data-testid="stChatInput"] {border-radius: var(--r-md);}
[data-testid="stBottomBlockContainer"] {background: var(--canvas);}
[data-testid="stCode"] pre {border: 1px solid var(--line); border-radius: var(--r-sm);}
[data-testid="stPopoverBody"] {border-radius: var(--r-md); box-shadow: var(--shadow-2); border: 1px solid var(--line);}
[data-testid="stSegmentedControl"] button {font-weight: 600;}
div[data-testid="stToast"] {border-radius: var(--r-md); box-shadow: var(--shadow-2);}
/* ---------- sidebar shell ---------- */
[data-testid="stSidebar"] {border-right: 1px solid var(--shell-line);}
[data-testid="stSidebar"][data-collapsed="false"] {width: 280px !important; min-width: 280px !important;}
[data-testid="stSidebarHeader"] {height: .5rem; padding: 0 .75rem; min-height: 0;}
[data-testid="stSidebarContent"] {padding-top: 0;}
[data-testid="stSidebarUserContent"] {padding: 0 .8rem 1.25rem .8rem;}
[data-testid="stSidebarCollapseButton"] {position: absolute; right: 6px; top: 4px; z-index: 5;}
[data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {color: var(--shell-ink-2);}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"] {padding: 5px 10px; margin: 0; border-radius: 6px;
  color: var(--shell-ink-2); min-height: 32px;}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"] p {font-size: 13.5px; color: #c9ced9;}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]:hover {background: var(--shell-2);}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"] span[data-testid="stIconMaterial"] {color: var(--shell-ink-2);}
[data-testid="stSidebar"] .st-key-navactive [data-testid="stPageLink-NavLink"] {background: #232838;
  box-shadow: inset 2px 0 0 var(--shell-accent);}
[data-testid="stSidebar"] .st-key-navactive [data-testid="stPageLink-NavLink"] p {color: #ffffff; font-weight: 600;}
[data-testid="stSidebar"] .st-key-navactive span[data-testid="stIconMaterial"] {color: var(--shell-accent) !important;}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {gap: .35rem;}
[data-testid="stSidebar"] .st-key-signout button {color: var(--shell-ink-2); padding: 0; min-height: 0;}
[data-testid="stSidebar"] [data-testid="stExpander"] details {background: var(--shell-2); border-color: var(--shell-line);}
.sbfocus {font-size: 11.5px; color: var(--shell-ink-2); line-height: 1.45; margin: -4px 2px 2px 2px;}
[data-testid="stSidebar"] [data-testid="stCaptionContainer"], [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {color: var(--shell-ink-2); opacity: 1;}
[data-testid="stSidebar"] [data-testid="stExpander"] button[kind="secondary"] {background: var(--shell); color: var(--shell-ink); border-color: var(--shell-line);}
[data-testid="stSidebar"] [data-testid="stExpander"] button[kind="secondary"]:hover {border-color: var(--shell-accent); color: #ffffff;}
.brand {display: flex; gap: 10px; align-items: center; padding: 20px 2px 14px 4px;}
.brand > div {white-space: normal; min-width: 0;}
.brand img {width: 32px; height: 32px; flex: none;}
.brand .b1 {font-size: 10.5px; font-weight: 600; color: var(--shell-ink-2); letter-spacing: .02em; line-height: 1.3; margin-top: 2px;}
.brand .b2 {font-size: 15px; font-weight: 650; color: #fff; letter-spacing: -0.01em; line-height: 1.25;}
.navgroup {font-size: 10.5px; font-weight: 650; letter-spacing: .09em; text-transform: uppercase; color: #7f879a;
  padding: 14px 10px 4px 10px;}
.sbrule {height: 1px; background: var(--shell-line); margin: 12px 0 6px 0;}
.sbuser {display: flex; align-items: center; gap: 10px; padding: 6px 2px 2px 2px;}
.sbuser .av {width: 30px; height: 30px; border-radius: 50%%; background: #2a3150; color: #dfe4ff; font-weight: 650;
  font-size: 12px; display: grid; place-items: center; flex: none; border: 1px solid #3a4266;}
.sbuser .n {font-size: 13px; color: #fff; font-weight: 600; line-height: 1.2;}
.sbuser .r {font-size: 11.5px; color: var(--shell-ink-2); line-height: 1.3;}
.sbnote {font-size: 11.5px; color: var(--shell-ink-2); line-height: 1.45; padding: 2px 2px;}
.sbnote .ms {font-size: 14px; vertical-align: -2px; margin-right: 4px;}
/* ---------- context bar & page header ---------- */
.ctxbar {display: flex; align-items: center; gap: 14px; flex-wrap: wrap; font-size: 12.5px; color: var(--ink-2);
  padding: 0 0 12px 0; border-bottom: 1px solid var(--line); margin: -6px 0 18px 0;}
.ctxbar .grp {display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;}
.ctxbar .k {color: var(--ink-3);}
.ctxbar .v {color: var(--ink); font-weight: 550;}
.ctxbar .sep {width: 1px; height: 16px; background: var(--line);}
.ctxbar .spacer {flex: 1;}
.ctxbar .ms {font-size: 15px; color: var(--ink-3);}
.status {display: inline-flex; align-items: center; gap: 7px; padding: 3px 10px 3px 8px; border-radius: 999px;
  background: var(--surface); border: 1px solid var(--line); font-weight: 600; color: var(--ink); font-size: 12px;}
.pulse {position: relative; width: 8px; height: 8px; border-radius: 50%%; background: var(--good, #0aac23); flex: none;}
.pulse.live::after {content: ""; position: absolute; inset: -4px; border-radius: 50%%; border: 2px solid #0aac23;
  opacity: 0; animation: calmpulse 2.8s ease-out infinite;}
.pulse.sample {background: var(--accent);}
@keyframes calmpulse {0%% {transform: scale(.6); opacity: .55;} 70%% {transform: scale(1.35); opacity: 0;} 100%% {opacity: 0;}}
@media (prefers-reduced-motion: reduce) {.pulse.live::after {animation: none;}}
.who {display: inline-flex; align-items: center; gap: 8px;}
.who .av {width: 24px; height: 24px; border-radius: 50%%; background: var(--accent-100); color: var(--accent-800);
  display: grid; place-items: center; font-size: 10.5px; font-weight: 700;}
.phead {display: flex; align-items: flex-end; gap: 16px; margin: 0 0 4px 0;}
.phead .eyebrow {margin-bottom: 4px;}
.phead h1 {font-size: 23px; line-height: 1.25; font-weight: 650; margin: 0; padding: 0; color: var(--ink);}
.phead .sub {color: var(--ink-2); font-size: 13.5px; margin-top: 5px; max-width: 880px;}
.eyebrow {font-size: 11px; font-weight: 650; letter-spacing: .085em; text-transform: uppercase; color: var(--ink-3);}
.eyebrow .idx {color: var(--accent); margin-right: 6px; font-variant-numeric: tabular-nums;}
.crumbs {font-size: 12.5px; color: var(--ink-3); margin-bottom: 8px;}
.crumbs b {color: var(--ink-2); font-weight: 600;}
.crumbs .ms {font-size: 14px; vertical-align: -3px; margin: 0 4px;}
/* ---------- cards ---------- */
.card {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); box-shadow: var(--shadow-1);
  padding: 16px 18px; margin: 0 0 2px 0;}
.card.flush {padding: 0; overflow: hidden;}
.card.tint {background: var(--surface-2);}
.card-h {display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 10px; row-gap: 2px; margin-bottom: 10px;}
.card-h .t {font-size: 14.5px; font-weight: 650; color: var(--ink); white-space: nowrap;}
.card-h .t .ms {font-size: 18px; color: var(--ink-3); margin-right: 6px; vertical-align: -4px;}
.card-h .s {font-size: 12.5px; color: var(--ink-3);}
.card-h .r {margin-left: auto; display: flex; gap: 6px; align-items: center;}
.card p {margin: 0 0 6px 0;}
.foot {font-size: 12px; color: var(--ink-3); margin-top: 10px; line-height: 1.5;}
.foot .ms {font-size: 14px; vertical-align: -3px; margin-right: 3px;}
.hr {height: 1px; background: var(--line); margin: 12px 0;}
/* ---------- chips & badges ---------- */
.chip {display: inline-flex; align-items: center; gap: 4px; height: 22px; padding: 0 8px 0 6px; border-radius: 5px;
  font-size: 12px; font-weight: 600; white-space: nowrap; border: 1px solid; vertical-align: middle; line-height: 1;}
.chip .ms {font-size: 14px; vertical-align: 0;}
.chip.mono span {font-family: var(--font-mono); font-weight: 500;}
%(tones)s
.chips {display: flex; flex-wrap: wrap; gap: 6px; align-items: center;}
.pbadge {display: inline-flex; align-items: center; height: 20px; padding: 0 7px; border-radius: 4px; font-size: 11px;
  font-weight: 600; letter-spacing: .02em; color: var(--ink-2); background: var(--surface); border: 1px solid var(--line-strong);
  white-space: nowrap;}
.tag {display: inline-flex; align-items: center; height: 18px; padding: 0 6px; border-radius: 4px; font-size: 10.5px;
  font-weight: 700; letter-spacing: .04em; text-transform: uppercase; background: var(--accent-50); color: var(--accent-700);
  border: 1px solid var(--accent-100); vertical-align: 1px;}
.svc {display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;}
.skey {display: inline-block; width: 8px; height: 8px; border-radius: 2px; flex: none;}
/* citations */
.cites {display: inline-flex; flex-wrap: wrap; gap: 4px; vertical-align: middle;}
.cite {display: inline-flex; align-items: center; gap: 3px; height: 20px; padding: 0 6px 0 4px; border-radius: 4px;
  font-family: var(--font-mono); font-size: 11.5px; font-weight: 500; white-space: nowrap; text-decoration: none !important;
  background: var(--accent-50); color: var(--accent-700) !important; border: 1px solid var(--accent-100); vertical-align: 1px;
  line-height: 1;}
.cite .ms {font-size: 13px; vertical-align: 0;}
.cite .go {font-size: 12px; margin-left: 1px; opacity: .7;}
.cite.linked {cursor: pointer; border-color: var(--accent-200);}
.cite.linked:hover {background: var(--accent); color: #fff !important; border-color: var(--accent);}
.cite-log {background: #f4f3ef; color: var(--ink) !important; border-color: var(--line-strong);}
.cite-deploy, .cite-inc {background: var(--surface); color: var(--ink-2) !important; border-color: var(--line-strong);}
/* ---------- KPI tiles ---------- */
.kpis {display: grid; grid-template-columns: repeat(var(--n), minmax(0, 1fr)); gap: 12px; margin: 2px 0 4px 0;}
.kpi {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); padding: 13px 15px 12px 15px;
  box-shadow: var(--shadow-1); min-width: 0;}
.kpi .l {font-size: 12.5px; color: var(--ink-2); font-weight: 550; display: flex; gap: 6px; align-items: center;}
.kpi .l .ms {font-size: 16px; color: var(--ink-3);}
.kpi .v {font-size: 26px; font-weight: 650; color: var(--ink); letter-spacing: -0.02em; line-height: 1.2; margin-top: 6px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}
.kpi .v small {font-size: 13px; color: var(--ink-3); font-weight: 550; letter-spacing: 0; margin-left: 3px;}
.kpi .c {font-size: 12px; color: var(--ink-3); margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}
.kpi .c .up {color: #a12626; font-weight: 600;}
.kpi .c .down {color: #1d6b2a; font-weight: 600;}
.kpi.attn {border-top: 2px solid var(--accent);}
/* ---------- notices (slim strips instead of loud alert boxes) ---------- */
.notice {display: flex; gap: 12px; align-items: center; background: var(--surface); border: 1px solid var(--line);
  border-left: 3px solid var(--line-strong); border-radius: var(--r-sm); padding: 9px 14px; font-size: 13px; color: var(--ink);
  box-shadow: var(--shadow-1); margin-bottom: 8px;}
.notice > .ms {font-size: 19px; color: var(--ink-2);}
.notice .grow {flex: 1; min-width: 0;}
.notice .meta {color: var(--ink-3); font-size: 12.5px;}
.notice.deploy {border-left-color: var(--accent);}
.notice.deploy > .ms {color: var(--accent);}
.notice.critical {border-left-color: #dc3c3d;}
.notice.critical > .ms {color: #a12626;}
.notice.serious {border-left-color: #f18a59;}
.notice.serious > .ms {color: #9a4316;}
.notice.good {border-left-color: #0aac23;}
.notice.good > .ms {color: #1d6b2a;}
/* ---------- empty state ---------- */
.empty {text-align: center; padding: 34px 20px; background: var(--surface); border: 1px dashed var(--line-strong);
  border-radius: var(--r-md); color: var(--ink-2);}
.empty .ms {font-size: 30px; color: var(--ink-3); display: block; margin: 0 auto 8px auto;}
.empty .t {font-weight: 650; color: var(--ink); font-size: 14.5px;}
.empty .d {font-size: 13px; color: var(--ink-3); max-width: 520px; margin: 4px auto 0 auto;}
/* ---------- tables ---------- */
.dt-wrap {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); box-shadow: var(--shadow-1);
  overflow-x: auto;}
table.dt {width: 100%%; border-collapse: separate; border-spacing: 0; font-size: 13px; color: var(--ink);}
table.dt th {position: sticky; top: 0; background: var(--surface-2); text-align: left; font-size: 11px; font-weight: 650;
  letter-spacing: .06em; text-transform: uppercase; color: var(--ink-3); padding: 9px 12px; border-bottom: 1px solid var(--line);
  white-space: nowrap;}
table.dt td.wrap {white-space: normal; min-width: 110px; max-width: 170px; line-height: 1.35;}
table.dt td.wide {white-space: normal; min-width: 180px; max-width: 260px; line-height: 1.35;}
table.dt td {padding: 9px 12px; border-bottom: 1px solid #efede7; vertical-align: middle;}
table.dt tr:last-child td {border-bottom: 0;}
table.dt td.num, table.dt th.num {text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap;}
table.dt td.nowrap {white-space: nowrap;}
table.dt tbody tr.click {cursor: pointer;}
table.dt tbody tr.click:hover td {background: #f7f8fe;}
table.dt tbody tr.click:focus {outline: 2px solid var(--accent); outline-offset: -2px;}
table.dt tbody tr.click:hover td.go .ms {color: var(--accent); transform: translateX(2px);}
table.dt td.go {width: 28px; padding-left: 0; text-align: right;}
table.dt td.go .ms {color: var(--line-strong); font-size: 20px; transition: transform .12s ease;}
.tpl {font-family: var(--font-mono); font-size: 12.2px; color: var(--ink); line-height: 1.45; overflow-wrap: anywhere;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; max-width: 460px; min-width: 240px;}
.tpl-meta {font-size: 11.5px; color: var(--ink-3); margin-top: 3px; display: flex; gap: 8px; align-items: center;
  white-space: nowrap;}
.tpl-meta .mono {font-size: 11px; color: var(--ink-2);}
.warnmark {color: #a12626; font-weight: 700;}
.meter {display: inline-block; width: 46px; height: 6px; border-radius: 3px; background: var(--accent-100);
  vertical-align: middle; overflow: hidden; margin-right: 6px;}
.meter i {display: block; height: 100%%; background: var(--accent); border-radius: 3px;}
.spark {display: block;}
/* ---------- log viewer ---------- */
.logv {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); overflow: hidden;
  box-shadow: var(--shadow-1);}
.logv-h {display: flex; gap: 16px; align-items: center; padding: 8px 12px; background: var(--surface-2);
  border-bottom: 1px solid var(--line); font-size: 11.5px; color: var(--ink-3); flex-wrap: wrap;}
.logv-h .lg {display: inline-flex; align-items: center; gap: 6px;}
.logv-h .sw {width: 10px; height: 10px; border-radius: 2px; display: inline-block;}
.ln {display: grid; grid-template-columns: 104px 46px 128px minmax(0, 1fr); gap: 12px; padding: 5px 12px 5px 9px;
  border-left: 3px solid transparent; font-family: var(--font-mono); font-size: 12px; line-height: 1.55;
  border-bottom: 1px solid #f3f1ec; scroll-margin-top: 90px;}
.ln:last-child {border-bottom: 0;}
.ln .g {color: var(--ink-3); font-size: 11px; line-height: 1.4;}
.ln .g b {display: block; color: var(--ink-2); font-weight: 500; font-size: 11.5px;}
.ln .m {white-space: pre-wrap; overflow-wrap: anywhere; color: var(--ink); min-width: 0;}
.ln .s {color: var(--ink-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;}
.ln .stack {color: var(--ink-3); font-size: 11.2px; display: block; white-space: pre; overflow: hidden; text-overflow: ellipsis;}
.ln .stack span {display: block; overflow: hidden; text-overflow: ellipsis;}
.ln.ctx .m {color: var(--ink-2);}
.ln.own {background: #fbfaf7; border-left-color: var(--line-strong);}
.ln.hit {background: #f3f5fe; border-left-color: var(--accent);}
.ln:target {background: #e3e9fd; box-shadow: inset 0 0 0 1px var(--accent-200); animation: flash 1.6s ease-out 1;}
@keyframes flash {0%% {background: #c9d4fb;} 100%% {background: #e3e9fd;}}
.ln .refs {display: flex; gap: 3px; flex-wrap: wrap; margin-top: 5px;}
.ref {display: inline-block; font-family: var(--font-ui); font-size: 10.5px; font-weight: 700; color: #fff;
  background: var(--accent); border-radius: 3px; padding: 1px 5px; line-height: 1.4; letter-spacing: .02em;}
.lvl {font-weight: 600; font-size: 11.5px;}
.lvl-ERROR, .lvl-FATAL, .lvl-CRITICAL {color: #a12626;}
.lvl-WARN, .lvl-WARNING {color: #8a5300;}
.lvl-INFO, .lvl-DEBUG, .lvl-TRACE {color: var(--ink-3);}
/* ---------- guide: claims, steps ---------- */
.claim {display: grid; grid-template-columns: 34px minmax(0,1fr) 150px; gap: 12px; padding: 12px 0;
  border-top: 1px solid #efede7; align-items: start;}
.claim:first-of-type {border-top: 0; padding-top: 2px;}
.claim .lbl {font-size: 11px; font-weight: 700; color: #fff; background: var(--accent); border-radius: 4px; text-align: center;
  padding: 3px 0; letter-spacing: .03em; margin-top: 1px;}
.claim .lbl.alt {background: var(--surface); color: var(--accent-700); border: 1px solid var(--accent-200);}
.claim .txt {font-size: 13.5px; color: var(--ink); line-height: 1.55;}
.claim .ev {margin-top: 7px; display: flex; gap: 6px; align-items: center; flex-wrap: wrap;}
.claim .ev .k {font-size: 11px; color: var(--ink-3); font-weight: 600; letter-spacing: .04em; text-transform: uppercase;}
.lik {font-size: 12px; color: var(--ink-2); text-align: right;}
.lik b {font-size: 15px; color: var(--ink); font-weight: 650; font-variant-numeric: tabular-nums;}
.lik .bar {height: 6px; background: var(--accent-100); border-radius: 3px; margin-top: 6px; overflow: hidden;}
.lik .bar i {display: block; height: 100%%; background: var(--accent); border-radius: 3px;}
.step {display: grid; grid-template-columns: 34px 104px minmax(0,1fr); gap: 10px; padding: 10px 0; border-top: 1px solid #efede7;
  align-items: start; font-size: 13.5px;}
.step:first-of-type {border-top: 0; padding-top: 2px;}
.step .n {font-weight: 650; color: var(--ink-3); font-variant-numeric: tabular-nums; padding-top: 2px;}
.step .a {line-height: 1.55;}
.step .a .cites {margin-left: 4px;}
.verify {display: flex; gap: 10px; background: #f2f9f3; border: 1px solid #cfe8d4; border-radius: var(--r-sm); padding: 10px 12px;
  font-size: 13px; margin-top: 10px; color: var(--ink);}
.verify .ms {color: #1d6b2a; font-size: 18px;}
.rootcause {font-size: 14.5px; line-height: 1.65; color: var(--ink);}
.reasons {margin: 0; padding: 0; list-style: none; counter-reset: r;}
.reasons li {counter-increment: r; display: grid; grid-template-columns: 22px minmax(0,1fr); gap: 8px; padding: 7px 0;
  border-top: 1px solid #efede7; font-size: 13.2px; line-height: 1.55;}
.reasons li:first-child {border-top: 0; padding-top: 0;}
.reasons li::before {content: counter(r); font-size: 11px; font-weight: 700; color: var(--accent-700); background: var(--accent-50);
  border: 1px solid var(--accent-100); border-radius: 50%%; width: 20px; height: 20px; display: grid; place-items: center;
  margin-top: 1px;}
/* ---------- blast radius path ---------- */
.path {display: flex; align-items: stretch; overflow-x: auto; padding: 6px 2px 4px 2px;}
.hop {flex: 1 1 0; min-width: 132px;}
.hop .rel {font-size: 10.5px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-3);
  margin-bottom: 6px;}
.hop.origin .rel {color: #a12626;}
.hop .node {display: flex; align-items: center; gap: 8px;}
.hop .dot {width: 14px; height: 14px; border-radius: 50%%; border: 3px solid; background: #fff; flex: none;
  box-shadow: 0 0 0 2px #fff;}
.hop.origin .dot {width: 16px; height: 16px; box-shadow: 0 0 0 3px #fdecec, 0 0 0 4px #f4c4c4;}
.hop .name {font-weight: 650; font-size: 14px; color: var(--ink); white-space: nowrap;}
.hop .info {margin: 7px 8px 0 22px; font-size: 12px; color: var(--ink-2); line-height: 1.6;}
.hop .info .t {font-family: var(--font-mono); font-size: 12px; color: var(--ink); font-variant-numeric: tabular-nums;}
.hop .info .d {color: var(--ink-3); font-size: 11.5px;}
.hop .ev {margin: 6px 0 0 22px;}
.link {flex: 0 0 76px; position: relative; margin: 0 8px 0 -14px;}
.link .ln2 {position: absolute; left: 0; right: 10px; top: 25px; border-top: 2px solid var(--ink-2);}
.link.prob .ln2 {border-top: 2px dashed var(--ink-3);}
.link .ah {position: absolute; right: 2px; top: 19px; width: 0; height: 0; border-top: 7px solid transparent;
  border-bottom: 7px solid transparent; border-left: 10px solid var(--ink-2);}
.link.prob .ah {border-left-color: var(--ink-3);}
.link .lt {position: absolute; left: 0; right: 10px; top: 32px; text-align: center; font-size: 10.5px; color: var(--ink-3);
  font-weight: 600; letter-spacing: .03em; white-space: nowrap;}
.link .lt0 {position: absolute; left: 0; right: 10px; top: 4px; text-align: center; font-size: 11px; color: var(--ink-2);
  font-family: var(--font-mono); white-space: nowrap;}
.pathkey {display: flex; gap: 16px; font-size: 11.5px; color: var(--ink-3); margin-top: 10px; flex-wrap: wrap;}
.pathkey .k1, .pathkey .k2 {display: inline-block; width: 22px; vertical-align: 3px; margin-right: 6px;}
.pathkey .k1 {border-top: 2px solid var(--ink-2);}
.pathkey .k2 {border-top: 2px dashed var(--ink-3);}
/* ---------- confidence meter ---------- */
.cm-top {display: flex; align-items: baseline; gap: 10px;}
.cm-score {font-size: 34px; font-weight: 650; letter-spacing: -0.02em; color: var(--ink); line-height: 1;}
.cm-of {font-size: 12.5px; color: var(--ink-3);}
.cm-bar {display: flex; gap: 2px; height: 14px; margin: 14px 0 4px 0;}
.cm-seg {position: relative; background: var(--accent-100); border-radius: 2px; overflow: visible;}
.cm-seg:first-child {border-radius: 7px 2px 2px 7px;}
.cm-seg:last-child {border-radius: 2px 7px 7px 2px;}
.cm-seg > i {position: absolute; left: 0; top: 0; bottom: 0; background: var(--accent); border-radius: inherit;}
.cm-seg.weak {background: #fbe9c5;}
.cm-seg.weak > i {background: repeating-linear-gradient(135deg, #c98a00 0 3px, #d99a10 3px 6px);}
.cm-labels {display: flex; gap: 2px;}
.cm-labels > div {font-size: 11px; color: var(--ink-3); overflow: hidden; white-space: nowrap; text-overflow: ellipsis;}
.cm-sig {display: grid; grid-template-columns: minmax(0,1fr) auto; gap: 2px 10px; padding: 8px 0; border-top: 1px solid #efede7;}
.cm-sig:first-of-type {border-top: 0;}
.cm-sig .nm {font-size: 13px; font-weight: 600; color: var(--ink);}
.cm-sig .nm .w {font-weight: 500; color: var(--ink-3); font-size: 11.5px; margin-left: 4px;}
.cm-sig .val {font-size: 13px; font-weight: 650; font-variant-numeric: tabular-nums; text-align: right; color: var(--ink);}
.cm-sig .note {grid-column: 1 / -1; font-size: 12px; color: var(--ink-3); line-height: 1.45;}
.weakest {display: inline-flex; align-items: center; gap: 3px; font-size: 10.5px; font-weight: 700; color: #7a5a00;
  background: #fdf5dc; border: 1px solid #efd995; border-radius: 4px; padding: 1px 5px; margin-left: 6px; letter-spacing: .02em;
  vertical-align: 1px; text-transform: uppercase;}
.weakest .ms {font-size: 12px;}
/* ---------- why P1 ---------- */
.sev-top {display: flex; align-items: center; gap: 10px;}
.sev-pts {font-size: 34px; font-weight: 650; letter-spacing: -0.02em; line-height: 1; color: var(--ink);}
.ruler {position: relative; margin: 30px 0 8px 0;}
.ruler .bands {display: flex; height: 10px; gap: 2px;}
.ruler .bands > div {height: 100%%; border-radius: 2px;}
.ruler .marker {position: absolute; top: -22px; transform: translateX(-50%%); text-align: center; z-index: 1;}
.ruler .marker b {display: block; font-size: 11px; font-weight: 700; color: var(--ink); white-space: nowrap;}
.ruler .marker i {display: block; width: 2px; height: 17px; background: var(--ink); margin: 1px auto 0 auto;}
.ruler .ticks {position: relative; height: 18px; font-size: 10.5px; color: var(--ink-3); margin-top: 2px;}
.ruler .ticks span {position: absolute; transform: translateX(-50%%); white-space: nowrap; top: 3px;
  font-variant-numeric: tabular-nums;}
.ledger {width: 100%%; border-collapse: collapse; font-size: 12.8px; margin-top: 6px;}
.ledger td {padding: 6px 0; border-top: 1px solid #efede7; vertical-align: top;}
.ledger td.f {color: var(--ink-2); width: 40%%; padding-right: 8px;}
.ledger td.v {color: var(--ink);}
.ledger td.p {text-align: right; font-variant-numeric: tabular-nums; font-weight: 650; white-space: nowrap; padding-left: 8px;}
.ledger tr.tot td {border-top: 1.5px solid var(--ink); font-weight: 700; color: var(--ink);}
/* ---------- impact ---------- */
.imp-sum {font-size: 13.5px; line-height: 1.55; color: var(--ink); margin-bottom: 12px; font-weight: 500;}
.figs {display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 0; border: 1px solid var(--line);
  border-radius: var(--r-sm); overflow: hidden;}
.figs > div {padding: 9px 11px; border-left: 1px solid var(--line); min-width: 0;}
.figs > div:first-child {border-left: 0;}
.figs .fv {font-size: 19px; font-weight: 650; color: var(--ink); letter-spacing: -0.01em; white-space: nowrap;}
.figs .fv small {font-size: 11.5px; color: var(--ink-3); font-weight: 550; letter-spacing: 0;}
.figs .fl {font-size: 11.5px; color: var(--ink-3); line-height: 1.35;}
.kv {display: grid; grid-template-columns: 104px minmax(0,1fr); gap: 7px 10px; font-size: 12.8px; margin-top: 12px;}
.kv .v .svc + .muted {margin-left: 2px;}
.kv .k {color: var(--ink-3);}
.kv .v {color: var(--ink); min-width: 0; overflow-wrap: anywhere;}
.bul {margin: 10px 0 0 0; padding-left: 18px; font-size: 12.8px; color: var(--ink-2);}
.bul li {margin: 2px 0;}
/* ---------- release guard ---------- */
.ba {display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 10px; border: 1px solid var(--line);
  border-radius: var(--r-sm); padding: 12px 14px; background: var(--surface-2);}
.ba .side .l {font-size: 11px; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-3);}
.ba .side .v {font-size: 26px; font-weight: 650; color: var(--ink); letter-spacing: -0.02em; line-height: 1.2;}
.ba .side .v small {font-size: 12px; color: var(--ink-3); font-weight: 550; letter-spacing: 0;}
.ba .side .d {font-size: 11.5px; color: var(--ink-3);}
.ba .mid {text-align: center; color: var(--ink-3);}
.ba .mid .ms {font-size: 22px;}
.ba .mid .x {display: block; font-size: 12px; font-weight: 700; color: #a12626;}
.ba .mid .x.ok {color: #1d6b2a;}
.vers {font-family: var(--font-mono); font-size: 13px; color: var(--ink-2);}
.vers b {color: var(--ink); font-weight: 600;}
/* ---------- ask ---------- */
.trace {border-left: 2px solid var(--line); margin: 4px 0 4px 6px; padding: 2px 0 2px 16px;}
.tstep {position: relative; padding: 6px 0 10px 0;}
.tstep::before {content: ""; position: absolute; left: -22px; top: 11px; width: 10px; height: 10px; border-radius: 50%%;
  background: var(--surface); border: 2px solid var(--accent);}
.tstep .tt {font-size: 13px;}
.tstep .tt b {font-family: var(--font-mono); font-size: 12.5px; font-weight: 600; color: var(--accent-700);}
.tstep .tt .args {font-family: var(--font-mono); font-size: 12px; color: var(--ink-2);}
.q {margin-top: 7px; border: 1px solid var(--line); border-radius: var(--r-sm); overflow: hidden; background: var(--surface);}
.q .qh {display: flex; gap: 8px; align-items: center; padding: 5px 10px; background: var(--surface-2);
  border-bottom: 1px solid var(--line); font-size: 11.5px; color: var(--ink-2);}
.q .qh .rows {margin-left: auto; font-variant-numeric: tabular-nums; font-weight: 600; color: var(--ink);}
.q .qh .rows.err {color: #a12626;}
.q pre {margin: 0; padding: 8px 10px; font-family: var(--font-mono); font-size: 12px; white-space: pre-wrap;
  overflow-wrap: anywhere; color: var(--ink); background: var(--surface);}
.sugg {display: flex; gap: 6px; align-items: center; font-size: 12px; color: var(--ink-3); margin: 4px 0 6px 0;}
/* ---------- login ---------- */
.st-key-loginbrand {background: var(--shell); border-radius: var(--r-lg); padding: 34px 34px 28px 34px !important;
  min-height: 520px; background-image: radial-gradient(circle at 85%% 10%%, rgba(142,162,255,.13), transparent 45%%);}
.lb-logo {display: flex; gap: 12px; align-items: center;}
.lb-logo img {width: 40px; height: 40px;}
.lb-logo .b1 {font-size: 12px; color: var(--shell-ink-2); font-weight: 600; letter-spacing: .02em;}
.lb-logo .b2 {font-size: 19px; color: #fff; font-weight: 650; letter-spacing: -0.01em;}
.lb-h {font-size: 27px; line-height: 1.25; color: #fff; font-weight: 650; letter-spacing: -0.02em; margin: 46px 0 10px 0;
  max-width: 460px;}
.lb-p {color: #b9bfcc; font-size: 14px; line-height: 1.6; max-width: 460px;}
.lb-list {margin-top: 26px; display: grid; gap: 14px;}
.lb-item {display: grid; grid-template-columns: 30px minmax(0,1fr); gap: 10px; color: #c9ced9; font-size: 13px; line-height: 1.5;}
.lb-item .ms {font-size: 19px; color: var(--shell-accent); background: #20253a; border-radius: 7px; width: 30px; height: 30px;
  display: grid; place-items: center;}
.lb-item b {color: #fff; font-weight: 600; display: block;}
.lb-foot {margin-top: 34px; font-size: 11.5px; color: #7f879a; border-top: 1px solid var(--shell-line); padding-top: 14px;}
.st-key-loginform {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-lg);
  padding: 30px 30px 24px 30px !important; box-shadow: var(--shadow-2);}
.lf-h {font-size: 20px; font-weight: 650; color: var(--ink); letter-spacing: -0.01em;}
.lf-s {font-size: 13px; color: var(--ink-3); margin: 4px 0 4px 0;}
.demo-ids {font-size: 12px; color: var(--ink-2); background: var(--surface-2); border: 1px solid var(--line);
  border-radius: var(--r-sm); padding: 10px 12px; line-height: 1.6;}
.demo-ids code {font-size: 11.5px;}
/* ---------- incident workspace: decision strip, SLA, routing, novelty ---------- */
.tag.solid {background: var(--accent); color: #fff; border-color: var(--accent);}
.tag.line {background: var(--surface); color: var(--ink-2); border-color: var(--line-strong);}
.decide {display: grid; grid-template-columns: 1.05fr 1.35fr 1fr; gap: 0; background: var(--surface);
  border: 1px solid var(--line); border-radius: var(--r-md); box-shadow: var(--shadow-1); margin: 4px 0 14px 0;}
.decide > div {padding: 13px 16px 14px 16px; border-left: 1px solid var(--line); min-width: 0;}
.decide > div:first-child {border-left: 0;}
.decide .dh {display: flex; align-items: center; gap: 8px; font-size: 11px; font-weight: 700; letter-spacing: .08em;
  text-transform: uppercase; color: var(--ink-3); margin-bottom: 8px;}
.decide .dh .r {margin-left: auto; letter-spacing: 0; text-transform: none;}
.decide .big {font-size: 15px; font-weight: 650; color: var(--ink); line-height: 1.35;}
.decide .why {font-size: 12.5px; color: var(--ink-2); line-height: 1.5; margin-top: 4px;}
.decide .foot {font-size: 11.5px; color: var(--ink-3); margin-top: 8px; line-height: 1.45;}
.slabar {position: relative; height: 12px; background: var(--sunken); border-radius: 3px; margin: 26px 0 6px 0;}
.slabar .age {position: absolute; left: 0; top: 0; bottom: 0; background: var(--ink-2); border-radius: 3px 0 0 3px;}
.slabar .rest {position: absolute; top: 0; bottom: 0; border-radius: 0 3px 3px 0;
  background: repeating-linear-gradient(135deg, var(--accent-200) 0 4px, var(--accent-100) 4px 8px);}
.slabar.at-risk .rest {background: repeating-linear-gradient(135deg, #efd995 0 4px, #fdf5dc 4px 8px);}
.slabar.breach .rest {background: repeating-linear-gradient(135deg, #f4c4c4 0 4px, #fdecec 4px 8px);}
.slabar .tgt {position: absolute; top: -20px; bottom: -3px; width: 2px; background: var(--ink); transform: translateX(-1px);}
.slabar .tgt b {position: absolute; top: -1px; left: 50%%; transform: translateX(-50%%); font-size: 10.5px; font-weight: 700;
  white-space: nowrap; color: var(--ink); background: var(--surface); padding: 0 3px; line-height: 1.3;}
.slaleg {display: flex; gap: 12px; flex-wrap: wrap; font-size: 11.5px; color: var(--ink-2);}
.slaleg i {display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px;}
.slaleg i.a {background: var(--ink-2);}
.slaleg i.e {background: repeating-linear-gradient(135deg, var(--accent-200) 0 3px, var(--accent-100) 3px 6px);}
.factors {display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px;}
.factor {display: inline-flex; gap: 5px; align-items: center; height: 20px; padding: 0 7px; border-radius: 4px; font-size: 11.5px;
  background: var(--surface-2); border: 1px solid var(--line); color: var(--ink-2); white-space: nowrap;}
.factor b {font-weight: 650; color: var(--ink); font-variant-numeric: tabular-nums;}
.depmark {display: flex; gap: 12px; align-items: center; background: var(--accent-50); border: 1px solid var(--accent-100);
  border-left: 3px solid var(--accent); border-radius: var(--r-sm); padding: 10px 14px; margin: 0 0 12px 0;
  font-size: 14px; color: var(--ink);}
.depmark .ms {color: var(--accent); font-size: 20px;}
.depmark b {font-weight: 650;}
.depmark .meta {margin-left: auto; font-size: 12px; color: var(--ink-3); white-space: nowrap;}
.simsum {display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); border: 1px solid var(--line); border-radius: var(--r-sm);
  margin: 2px 0 10px 0;}
.simsum > div {padding: 7px 10px; border-left: 1px solid var(--line);}
.simsum > div:first-child {border-left: 0;}
.simsum .fv {font-size: 16px; font-weight: 650; color: var(--ink); font-variant-numeric: tabular-nums; white-space: nowrap;}
.simsum .fl {font-size: 11px; color: var(--ink-3);}
.k8s {width: 100%%; border-collapse: collapse; font-size: 12px; margin-top: 8px;}
.k8s th {text-align: left; font-size: 10.5px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--ink-3);
  padding: 4px 6px 4px 0; border-bottom: 1px solid var(--line);}
.k8s td {padding: 5px 6px 5px 0; border-bottom: 1px solid #efede7; vertical-align: top; color: var(--ink);}
.k8s td.n, .k8s th.n {text-align: right; font-variant-numeric: tabular-nums;}
.k8s .pod {font-family: var(--font-mono); font-size: 11.5px; overflow-wrap: anywhere;}
.kev {display: grid; grid-template-columns: 54px 128px minmax(0,1fr); gap: 8px; padding: 6px 0; border-top: 1px solid #efede7;
  font-size: 12px; align-items: start;}
.kev:first-of-type {border-top: 0;}
.kev .t {font-family: var(--font-mono); font-size: 11.5px; color: var(--ink-2);}
.kev .msg {color: var(--ink-2); overflow-wrap: anywhere;}
.oneline {display: flex; gap: 8px; align-items: center; font-size: 12.5px; color: var(--ink-3); padding: 8px 2px;}
.oneline .ms {font-size: 17px;}
/* source links on evidence lines */
.logv.links .ln {grid-template-columns: 104px 46px 128px minmax(0, 1fr) 118px;}
.ln .lk {text-align: right;}
.srcl {display: inline-flex; align-items: center; gap: 4px; margin: 0; height: 21px; padding: 0 7px; border-radius: 4px;
  font-family: var(--font-ui); font-size: 11.5px; font-weight: 600; color: var(--accent-700) !important; background: var(--surface);
  border: 1px solid var(--accent-200); text-decoration: none !important; cursor: pointer; white-space: nowrap; line-height: 1;}
.srcl:hover {background: var(--accent-50); border-color: var(--accent-400);}
.srcl .ms {font-size: 14px;}
.svcmap-h {display: flex; align-items: baseline; gap: 10px; margin: 18px 0 8px 0; flex-wrap: wrap;}
.svcmap-h .t {font-size: 15.5px; font-weight: 650; color: var(--ink);}
.svcmap-h .t .ms {font-size: 18px; color: var(--ink-3); margin-right: 6px; vertical-align: -4px;}
.svcmap-h .s {font-size: 12.5px; color: var(--ink-3);}
.svcmap-h .r {margin-left: auto; display: flex; gap: 6px;}
/* heatmap (one sequential hue; numbers in the cells) */
.hm {display: grid; gap: 3px; grid-template-columns: minmax(120px, 170px) repeat(var(--cols), minmax(0, 1fr)) 128px;
  align-items: center; font-size: 11.5px;}
.hm .hl {color: var(--ink); font-weight: 550; font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  padding-right: 8px;}
.hm .hh {color: var(--ink-3); font-size: 10.5px; text-align: center; font-variant-numeric: tabular-nums; padding-bottom: 2px;
  white-space: nowrap; overflow: hidden;}
.hm .hh.skip {visibility: hidden;}
.hm .c {height: 32px; border-radius: 4px; display: flex; align-items: center; justify-content: center;
  font-variant-numeric: tabular-nums; font-weight: 550; color: var(--ink); background: var(--surface-2);
  border: 1px solid transparent;}
.hm .c.z {color: var(--line-strong); border-color: var(--line); background: var(--surface);}
.hm .c.dk {color: #fff;}
.hm .tt {padding-left: 10px; display: flex; gap: 6px; align-items: center; justify-content: flex-end;
  font-variant-numeric: tabular-nums; font-weight: 650; color: var(--ink); font-size: 12.5px;}
.hmleg {display: flex; gap: 10px; align-items: center; margin-top: 10px; font-size: 11.5px; color: var(--ink-3); flex-wrap: wrap;}
.hmleg .ramp {display: inline-flex; gap: 2px;}
.hmleg .ramp i {width: 26px; height: 10px; border-radius: 2px; display: inline-block;}
.hmleg .ramp span {display: inline-flex; flex-direction: column; align-items: center; gap: 2px; font-size: 10px;
  font-variant-numeric: tabular-nums;}
/* status tiles (icon + label + count) */
.stiles {display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px;}
.stile {border: 1px solid; border-radius: var(--r-md); padding: 10px 12px;}
.stile .l {display: flex; gap: 6px; align-items: center; font-size: 12.5px; font-weight: 600;}
.stile .l .ms {font-size: 17px;}
.stile .v {font-size: 24px; font-weight: 650; letter-spacing: -0.02em; color: var(--ink); margin-top: 4px; line-height: 1.15;}
.stile .c {font-size: 11.5px; color: var(--ink-2); margin-top: 2px;}
.stile.zero {background: var(--surface) !important; border-color: var(--line) !important;}
.stile.zero .l {color: var(--ink-2) !important;}
/* compact item lists (aging, queue, handover) */
.ilist {display: flex; flex-direction: column;}
.irow {display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 10px; align-items: start; padding: 9px 0;
  border-top: 1px solid #efede7;}
.irow:first-child {border-top: 0; padding-top: 2px;}
.irow .t {font-size: 13px; color: var(--ink); line-height: 1.4;}
.irow .t .mono {font-size: 12px;}
.irow .m {font-size: 11.5px; color: var(--ink-3); margin-top: 2px; line-height: 1.45;}
.irow .r {text-align: right; display: flex; flex-direction: column; gap: 4px; align-items: flex-end;}
.irow .age {font-variant-numeric: tabular-nums; font-weight: 650; font-size: 13px; color: var(--ink);}
/* report narrative */
.narr {background: var(--surface); border: 1px solid var(--line); border-left: 3px solid var(--accent); border-radius: var(--r-md);
  padding: 14px 18px; font-size: 14.5px; line-height: 1.6; color: var(--ink);}
.narr .by {display: flex; gap: 8px; align-items: center; margin-top: 10px; font-size: 11.5px; color: var(--ink-3);}
.narr p {margin: 0 0 8px 0;}
.narr p:last-of-type {margin-bottom: 0;}
.counts {display: flex; gap: 8px; flex-wrap: wrap; margin: 10px 0 4px 0;}
.idtag {font-family: var(--font-mono); font-size: 12px; padding: 0 5px; border: 1px solid var(--line-strong); border-radius: 4px;
  background: var(--surface-2); color: var(--ink-2); white-space: nowrap;}
/* queue columns */
.qhead {display: flex; gap: 8px; align-items: center; margin: 4px 0 8px 0;}
.qhead .n {font-size: 12.5px; color: var(--ink-3);}
.qcard {background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); padding: 11px 13px; margin-bottom: 8px;}
.qcard .tpl {font-family: var(--font-mono); font-size: 12px; color: var(--ink); line-height: 1.45; overflow-wrap: anywhere;}
.qcard .who {font-size: 12px; color: var(--ink-2); margin-top: 6px;}
.qcard .why {font-size: 11.5px; color: var(--ink-3); margin-top: 3px; line-height: 1.45;}
.qcard .chips {margin-top: 8px;}
.hop .tnote {display: flex; gap: 4px; align-items: flex-start; margin-top: 6px; font-size: 11px; line-height: 1.4;
  color: #7a5a00; background: #fdf5dc; border: 1px solid #efd995; border-radius: 4px; padding: 3px 6px; white-space: normal;}
.hop .tnote .ms {font-size: 13px;}
/* unified timeline */
.utl {position: relative;}
.ute {display: grid; grid-template-columns: 84px 18px minmax(0, 1fr) auto; gap: 10px; padding: 8px 0; align-items: start;
  border-top: 1px solid #efede7;}
.ute:first-child {border-top: 0;}
.ute .tm {font-family: var(--font-mono); font-size: 12px; color: var(--ink); text-align: right; line-height: 1.35;}
.ute .tm small {display: block; color: var(--ink-3); font-size: 10.5px;}
.ute .dot {width: 12px; height: 12px; border-radius: 50%%; margin: 3px auto 0 auto; border: 2px solid #fff;
  box-shadow: 0 0 0 1px var(--line-strong);}
.ute .bd {min-width: 0;}
.ute .hd {display: flex; gap: 6px; align-items: center; flex-wrap: wrap; font-size: 12.5px;}
.ute .tx {font-family: var(--font-mono); font-size: 12px; color: var(--ink); margin-top: 4px; overflow-wrap: anywhere;
  line-height: 1.45;}
.ute .burst {font-size: 11.5px; color: var(--ink-3); margin-top: 3px; font-variant-numeric: tabular-nums;}
.ute .burst b {color: var(--ink-2); font-weight: 650;}
.ute.deploy {background: var(--accent-50); border-radius: var(--r-sm, 6px); border-top-color: transparent; padding: 8px 6px;}
.ute.deploy + .ute {border-top-color: transparent;}
.ute.k8s .tx {font-family: var(--font-ui);}
.utl-leg {display: flex; gap: 12px; flex-wrap: wrap; font-size: 11.5px; color: var(--ink-3); margin-bottom: 6px;}
.utl-leg span {display: inline-flex; gap: 5px; align-items: center;}
.utl-leg i {width: 10px; height: 10px; border-radius: 50%%; display: inline-block;}
/* permission matrix */
.pm {width: 100%%; border-collapse: collapse; font-size: 12.5px;}
.pm th {font-size: 10.5px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--ink-3);
  text-align: center; padding: 6px 6px; border-bottom: 1px solid var(--line);}
.pm th:first-child, .pm td:first-child {text-align: left;}
.pm td {padding: 6px 6px; border-bottom: 1px solid #efede7; text-align: center; color: var(--ink);}
.pm td:first-child {font-family: var(--font-mono); font-size: 11.5px; color: var(--ink-2);}
.pm .y {color: #1d6b2a; font-size: 17px;}
.pm .n {color: var(--line-strong);}
"""


def _tone_css() -> str:
    return "\n".join(f".tone-{k} {{background:{bg}; border-color:{bd}; color:{ink};}}" for k, (bg, bd, ink) in TONES.items())


def inject_css() -> None:
    st.html("<style>" + CSS % {"vars": _root_vars(), "font_ui": FONT_UI, "font_mono": FONT_MONO,
                                "tones": _tone_css()} + "</style>")


# ---------------------------------------------------------------------------------------------
# Layout primitives
# ---------------------------------------------------------------------------------------------

def page_header(title: str, sub: str | None = None, eyebrow: str | None = None, crumbs: list[str] | None = None) -> None:
    eyebrow = eyebrow or st.session_state.get("_group")
    crumb = ""
    if crumbs:
        crumb = '<div class="crumbs">' + icon("chevron_right").join(
            (f"<b>{esc(c)}</b>" if i == len(crumbs) - 1 else esc(c)) for i, c in enumerate(crumbs)) + "</div>"
    st.html(f'{crumb}<div class="phead"><div>{f"<div class=eyebrow>{esc(eyebrow)}</div>" if eyebrow and not crumbs else ""}'
            f'<h1>{esc(title)}</h1>{f"<div class=sub>{sub}</div>" if sub else ""}</div></div>')


def tenant_scope(tenants: list[str] | None, meta: dict[str, Any]) -> tuple[str, str]:
    """(label, tooltip) for the clients this user may see: "Client A only" for a tenant-limited user."""
    ts = [t for t in (tenants or []) if t]
    if ts and "*" not in ts:
        return (", ".join(ts) + " only", "Your account is limited to these clients")
    return (meta.get("client") or "All clients", "All clients this installation serves")


def context_bar(meta: dict[str, Any], user: dict[str, Any], scope: str, window: int,
                tenants: list[str] | None = None, persona: str | None = None) -> None:
    """Top bar on every page: client scope, application and window, data status, model mode, signed-in user."""
    if meta.get("clock") == "data":
        status = (f'<span class="status" title="Sample batch; the clock is pinned to the newest event">'
                  f'<i class="pulse sample"></i>Sample data · {esc(hhmm(meta.get("now")))} UTC</span>')
    elif meta.get("demo"):
        status = '<span class="status"><i class="pulse live"></i>Live demo · synthetic data</span>'
    else:
        status = '<span class="status"><i class="pulse live"></i>Live · polling sources</span>'
    llm = meta.get("llm") or "none"
    mode = "Evidence mode" if llm == "none" else f"LLM · {llm}"
    win = f"Last {window // 60} h" if window >= 60 else f"Last {window} min"
    role = ROLE_LABEL.get(user.get("role", ""), str(user.get("role", "")).replace("_", " ").title())
    if persona:
        role = f"{role} · {persona}"
    client_label, client_tip = tenant_scope(tenants, meta)
    limited = bool(tenants) and "*" not in (tenants or [])
    st.html(
        f'<div class="ctxbar">'
        f'<span class="grp" title="{esc(client_tip)}">{icon("lock_person" if limited else "apartment")}'
        f'<span class="v">{esc(client_label)}</span></span>'
        f'<span class="sep"></span>'
        f'<span class="grp" title="Scope and time window">{icon("filter_alt")}<span class="v">{esc(scope)}</span>'
        f'<span class="k">·</span><span class="v">{esc(win)}</span></span>'
        f'<span class="sep"></span>{status}'
        f'<span class="spacer"></span>'
        f'<span class="grp" title="How guides are written">{icon("psychology")}<span class="k">{esc(mode)}</span></span>'
        f'<span class="sep"></span>'
        f'<span class="who"><span class="av">{esc(initials(user.get("name", "")))}</span>'
        f'<span><span class="v">{esc(user.get("name", ""))}</span> <span class="k">· {esc(role)}</span></span></span>'
        f'</div>')


def card(body: str, title: str | None = None, sub: str | None = None, ic: str | None = None, right: str = "",
         cls: str = "", eyebrow: str | None = None) -> str:
    head = ""
    if title or right:
        head = (f'<div class="card-h"><span class="t">{icon(ic) if ic else ""}{esc(title or "")}</span>'
                f'{f"<span class=s>{sub}</span>" if sub else ""}<span class="r">{right}</span></div>')
    eb = f'<div class="eyebrow" style="margin-bottom:6px">{eyebrow}</div>' if eyebrow else ""
    return f'<div class="card {cls}">{eb}{head}{body}</div>'


def show(markup: str) -> None:
    st.html(markup)


def section_title(title: str, sub: str | None = None, ic: str | None = None, right: str = "") -> None:
    st.html(f'<div class="card-h" style="margin:14px 0 8px 0"><span class="t" style="font-size:15.5px">'
            f'{icon(ic) if ic else ""}{esc(title)}</span>{f"<span class=s>{sub}</span>" if sub else ""}'
            f'<span class="r">{right}</span></div>')


def kpis(items: list[dict[str, Any]]) -> None:
    """Stat tiles: label, value (proportional figures), optional unit and one line of context."""
    tiles = []
    for it in items:
        unit = f"<small>{esc(it['unit'])}</small>" if it.get("unit") else ""
        tip = f' title="{esc(it["help"])}"' if it.get("help") else ""
        tiles.append(f'<div class="kpi{" attn" if it.get("attn") else ""}"{tip}>'
                     f'<div class="l">{icon(it["icon"]) if it.get("icon") else ""}{esc(it["label"])}</div>'
                     f'<div class="v">{it["value"]}{unit}</div>'
                     f'<div class="c">{it.get("context") or "&nbsp;"}</div></div>')
    st.html(f'<div class="kpis" style="--n:{len(items)}">{"".join(tiles)}</div>')


def notice(kind: str, ic: str, body: str, meta: str = "") -> None:
    st.html(f'<div class="notice {kind}">{icon(ic)}<div class="grow">{body}</div>'
            f'{f"<div class=meta>{meta}</div>" if meta else ""}</div>')


def empty_state(ic: str, title: str, detail: str = "") -> None:
    st.html(f'<div class="empty">{icon(ic)}<div class="t">{esc(title)}</div>'
            f'{f"<div class=d>{esc(detail)}</div>" if detail else ""}</div>')


def sparkline(values: list[float], width: int = 84, height: int = 24) -> str:
    """12-point trend: de-emphasis ink with the current period dotted in the accent (inline SVG)."""
    vals = [float(v or 0) for v in values or []]
    if not vals or max(vals) <= 0:
        return f'<svg class="spark" width="{width}" height="{height}"><line x1="1" x2="{width - 4}" y1="{height - 3}" ' \
               f'y2="{height - 3}" stroke="{T["line_strong"]}" stroke-width="1.5"/></svg>'
    top = max(vals)
    n = len(vals)
    pts = [(2 + i * (width - 8) / max(n - 1, 1), height - 3 - (v / top) * (height - 7)) for i, v in enumerate(vals)]
    d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f"2,{height - 3} " + d + f" {pts[-1][0]:.1f},{height - 3}"
    lx, ly = pts[-1]
    return (f'<svg class="spark" width="{width}" height="{height}" role="img" aria-label="Trend, peak {top:.0f} per bucket">'
            f'<polygon points="{area}" fill="{T["ink_3"]}" fill-opacity=".10"/>'
            f'<polyline points="{d}" fill="none" stroke="{T["ink_3"]}" stroke-width="1.5" stroke-linejoin="round" '
            f'stroke-linecap="round"/><circle cx="{lx:.1f}" cy="{ly:.1f}" r="2.6" fill="{T["accent"]}" stroke="#fff" '
            f'stroke-width="1.2"/></svg>')


def mini_meter(value: float | None) -> str:
    if value is None:
        return ""
    v = min(max(float(value), 0.0), 1.0)
    return f'<span class="meter" aria-hidden="true"><i style="width:{v * 100:.0f}%"></i></span>'


# ---------------------------------------------------------------------------------------------
# Clickable data table (components v2: rendered in the page DOM, rows report clicks back to Python)
# ---------------------------------------------------------------------------------------------

_TABLE_JS = """
export default function(component) {
  const { data, setTriggerValue, parentElement } = component;
  let root = parentElement.querySelector(':scope > .ela-table');
  if (!root) { root = document.createElement('div'); root.className = 'ela-table'; parentElement.appendChild(root); }
  if (root.getAttribute('data-sig') !== data.sig) { root.innerHTML = data.html; root.setAttribute('data-sig', data.sig); }
  root.querySelectorAll('tr[data-id]').forEach((row) => {
    const open = () => setTriggerValue('open', row.getAttribute('data-id'));
    row.onclick = open;
    row.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } };
  });
}
"""
try:
    _TABLE = st.components.v2.component("ela_clickable_table", js=_TABLE_JS, isolate_styles=False)
except Exception:  # noqa: BLE001  (older Streamlit without components v2: fall back to a static table)
    _TABLE = None


def table(columns: list[tuple[str, str]], rows: list[dict[str, Any]], key: str, row_id: str | None = None,
          caption: str | None = None) -> str | None:
    """Render a designed table. ``columns`` is [(header, css class)], rows hold pre-rendered HTML cells under
    the header names. If ``row_id`` names a row field, rows are clickable and the clicked id is returned."""
    head = "".join(f'<th class="{c}">{esc(h)}</th>' for h, c in columns)
    if row_id:
        head += '<th class="go"></th>'
    body = []
    for r in rows:
        cells = "".join(f'<td class="{c}">{r.get(h, "")}</td>' for h, c in columns)
        if row_id:
            body.append(f'<tr class="click" tabindex="0" data-id="{esc(r[row_id])}" title="Open in the incident workspace">'
                        f'{cells}<td class="go">{icon("chevron_right")}</td></tr>')
        else:
            body.append(f"<tr>{cells}</tr>")
    markup = f'<div class="dt-wrap"><table class="dt"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
    if caption:
        markup += f'<div class="foot">{caption}</div>'
    if not row_id or _TABLE is None:
        st.html(markup)
        return None
    sig = str(abs(hash(markup)))
    res = _TABLE(data={"html": markup, "sig": sig}, key=key, on_open_change=lambda: None)
    return getattr(res, "open", None) if res is not None else None


# ---------------------------------------------------------------------------------------------
# Log viewer with evidence anchors
# ---------------------------------------------------------------------------------------------

def log_view(lines: list[dict[str, Any]], refs: dict[str, list[str]] | None = None,
             colors: dict[str, str] | None = None, cited: bool = True,
             links: dict[str, dict[str, Any]] | None = None, key: str = "logv") -> None:
    """Masked log excerpt. Cited lines are marked and carry the labels of the claims that cite them;
    citation chips elsewhere on the page link here (#ev-log-N). ``links`` (log id -> source link) adds
    "Open in Splunk" or "Copy SPL" at the end of the line, so the evidence can be checked on the source platform."""
    refs = refs or {}
    links = links or {}
    rows = []
    for ln in lines:
        lid = ln.get("id") or ""
        is_hit = cited and (ln.get("cited") or lid in refs)
        cls = "hit" if is_hit else ("own" if ln.get("own") else "ctx")
        msg = esc(ln.get("message", ""))
        if ln.get("stack"):
            stack = "".join(f"<span>{esc(x)}</span>" for x in str(ln["stack"]).splitlines()[:5])
            msg += f'<span class="stack">{stack}</span>'
        tags = "".join(f'<span class="ref">{esc(r)}</span>' for r in refs.get(lid, [])) if is_hit else ""
        lvl = esc(ln.get("level", ""))
        rows.append(
            f'<div class="ln {cls}" id="{anchor_id(lid)}"><span class="g"><b>{esc(hhmm(ln.get("ts"), True))}</b>{esc(lid)}'
            f'{f"<span class=refs>{tags}</span>" if tags else ""}</span>'
            f'<span class="lvl lvl-{lvl}">{lvl}</span><span class="s">{svc_label(ln.get("service", ""), colors)}</span>'
            f'<span class="m">{msg}</span>'
            f'{f"<span class=lk>{source_link(links.get(lid))}</span>" if links else ""}</div>')
    legend = (f'<span class="lg"><i class="sw" style="background:{T["accent"]}"></i>Cited by the guide '
              f'(labels show which claim)</span><span class="lg"><i class="sw" style="background:{T["line_strong"]}"></i>'
              f'This template</span><span class="lg"><i class="sw" style="background:#fff;border:1px solid {T["line"]}"></i>'
              f'Context, same application ±5 min</span><span class="lg" style="margin-left:auto">All values masked</span>')
    markup = f'<div class="logv{" links" if links else ""}"><div class="logv-h">{legend}</div>{"".join(rows)}</div>'
    if links:
        html_with_copy(markup, key)  # copy buttons need a script; st.html is sanitised
    else:
        st.html(markup)


# ---------------------------------------------------------------------------------------------
# Guide signature panels
# ---------------------------------------------------------------------------------------------

SIGNAL_WEIGHTS = (("retrieval", 0.30), ("classifier", 0.25), ("consistency", 0.25), ("evidence", 0.20))


def confidence_meter(conf: dict[str, Any] | None) -> str:
    """Segmented bar: one segment per signal, width = its weight in the score, fill = the signal's value.
    The filled length therefore adds up to the score. The weakest signal is hatched and labelled."""
    conf = conf or {}
    score = float(conf.get("score") or 0.0)
    sig = conf.get("signals") or {}
    notes = sig.get("notes") or {}
    vals = {k: float(sig.get(k) or 0.0) for k, _ in SIGNAL_WEIGHTS}
    weakest = conf.get("weakest") or (min(vals, key=vals.get) if vals else "")
    segs, labels, rows = [], [], []
    for k, w in SIGNAL_WEIGHTS:
        v = min(max(vals[k], 0.0), 1.0)
        weak = " weak" if k == weakest else ""
        segs.append(f'<div class="cm-seg{weak}" style="flex:{w}" title="{k.title()} {v:.2f} × weight {w:.2f}">'
                    f'<i style="width:{v * 100:.1f}%"></i></div>')
        labels.append(f'<div style="flex:{w}">{k.title()}</div>')
        flag = f'<span class="weakest">{icon("south_east")}Weakest</span>' if k == weakest else ""
        rows.append(f'<div class="cm-sig"><span class="nm">{k.title()}<span class="w">×{w:.2f}</span>{flag}</span>'
                    f'<span class="val">{v:.2f}</span>'
                    f'{f"<span class=note>{esc(notes[k])}</span>" if notes.get(k) else ""}</div>')
    head = (f'<div class="cm-top"><span class="cm-score">{score:.2f}</span><span class="cm-of">of 1.00</span>'
            f'<span style="margin-left:auto">{band_chip(conf.get("band"))}</span></div>')
    foot = ('<div class="foot">Each segment is one signal; its width is the signal\'s weight and its fill the signal\'s '
            'value, so the filled length is the score. High ≥ 0.75 · medium ≥ 0.50 · below that the guide escalates.</div>')
    return head + f'<div class="cm-bar" role="img" aria-label="Confidence {score:.2f}">{"".join(segs)}</div>' \
        f'<div class="cm-labels">{"".join(labels)}</div><div style="margin-top:8px">{"".join(rows)}</div>' + foot


def severity_explainer(detail: dict[str, Any] | None, severity: str | None) -> str | None:
    """Why this severity: the points ledger and where the total falls on the P4-P1 ruler."""
    if not detail:
        return None
    sev = detail.get("severity") or severity or "P4"
    pts = detail.get("points")
    reasons = detail.get("reasons") or []
    th = detail.get("thresholds") or {}
    label = detail.get("label") or SEVERITY.get(sev, SEVERITY["P4"])[2]
    tone, ic, _ = SEVERITY.get(sev, SEVERITY["P4"])
    out = [f'<div class="sev-top">{chip(f"{sev} · {label}", tone, ic, cls="sev")}'
           + (f'<span class="sev-pts" style="margin-left:auto">{float(pts):.1f}</span><span class="cm-of">points</span>'
              if pts is not None else "") + "</div>"]
    try:
        p1, p2, p3 = float(th["P1"]), float(th["P2"]), float(th["P3"])
        top = max(p1 * 1.4, float(pts or 0) * 1.08, p1 + 1)
        bands = [("P4", 0, p3), ("P3", p3, p2), ("P2", p2, p1), ("P1", p1, top)]
        bdivs = "".join(f'<div style="flex:{hi - lo};background:{TONES[SEVERITY[k][0]][1]}" title="{k}: {lo:g} points and up"></div>'
                        for k, lo, hi in bands)
        ticks = "".join(f'<span style="left:{lo / top * 100:.1f}%">{k} ≥ {lo:g}</span>' for k, lo, _ in bands[1:])
        marker = ""
        if pts is not None:
            marker = (f'<div class="marker" style="left:{min(float(pts) / top, 1) * 100:.1f}%">'
                      f'<b>{float(pts):.1f}</b><i></i></div>')
        out.append(f'<div class="ruler">{marker}<div class="bands">{bdivs}</div><div class="ticks">{ticks}</div></div>')
    except (KeyError, TypeError, ValueError):
        pass
    if reasons:
        trs = "".join(f'<tr><td class="f">{esc(r.get("factor"))}</td><td class="v">{esc(r.get("value"))}</td>'
                      f'<td class="p">+{float(r.get("points") or 0):.1f}</td></tr>' for r in reasons)
        total = f'<tr class="tot"><td class="f">Total</td><td></td><td class="p">{float(pts):.1f}</td></tr>' \
            if pts is not None else ""
        out.append(f'<table class="ledger">{trs}{total}</table>')
    foot = []
    levels = detail.get("levels") or {}
    if levels:
        foot.append("Events by level: " + " · ".join(f"{num(v)} {esc(k)}" for k, v in
                                                     sorted(levels.items(), key=lambda kv: -(kv[1] or 0))))
    by_platform = detail.get("by_platform") or {}
    if by_platform:
        foot.append("Read from: " + " · ".join(
            f'{platform_badge(pl)} ' + ", ".join(f"{num(n)} {esc(lv)}" for lv, n in (counts or {}).items())
            for pl, counts in by_platform.items()))
    if foot:
        out.append('<div class="foot">' + "<br>".join(foot) + "</div>")
    return "".join(out)


TREND = {"rising": ("critical", "trending_up", "Rising"), "steady": ("neutral", "trending_flat", "Steady"),
         "falling": ("good", "trending_down", "Falling"), "new": ("serious", "fiber_new", "New"),
         "quiet": ("neutral", "pause_circle", "Quiet")}


def trend_chip(trend: str | None) -> str:
    if trend not in TREND:
        return ""
    tone, ic, label = TREND[trend]
    return chip(label, tone, ic, title="Error rate in the last 15 minutes against the 15 minutes before")


def _svc_item(x: Any) -> tuple[str, str]:
    """(name, detail) for a service entry that may be a dict or a plain string."""
    if isinstance(x, dict):
        name = x.get("service") or "?"
        bits = [x.get("relation"), PLATFORM_LABEL.get(x.get("platform"), x.get("platform"))]
        if x.get("errors") is not None:
            bits.append(f"{num(x['errors'])} errors")
        if x.get("distance") is not None:
            bits.append(f"{x['distance']} hop{'s' if x['distance'] != 1 else ''} away")
        if x.get("tier"):
            bits.append(f"tier {x['tier']}")
        return name, " · ".join(str(b) for b in bits if b) + (f" · {x['why']}" if x.get("why") else "")
    return str(x), ""


def impact_panel(impact: dict[str, Any] | None, targets: set[str] | None = None) -> str | None:
    """'If not fixed': live rate and trend, requests affected so far, the projection for the next hour,
    who is affected or at risk, the business service and the precedent."""
    if not impact:
        return None
    out = []
    summary = re.sub(r"^\s*If (nothing is done|not fixed)\s*:\s*", "", impact.get("summary") or "", flags=re.I)
    if summary:
        out.append(f'<div class="imp-sum">{rich(summary[:1].upper() + summary[1:], targets, bare=False)}</div>')
    label = impact.get("label") or ("failed requests" if (impact.get("level") or "ERROR") != "WARN" else "requests with warnings")
    rate, prev = impact.get("rate_per_min"), impact.get("previous_rate_per_min")
    affected = impact.get("affected_requests", impact.get("failed_requests"))
    figs = []
    if rate is not None:
        was = f"previous 15 min {float(prev):.1f}/min" if prev is not None else "events per minute"
        figs.append(f'<div><div class="fv">{float(rate):,.1f}<small> /min</small></div><div class="fl">Now · {esc(was)}</div></div>')
    if affected is not None:
        dur = impact.get("duration_minutes")
        since = f" in {float(dur):.0f} min" if dur is not None else " so far"
        basis = f' title="Counted as {esc(impact["basis"])}"' if impact.get("basis") else ""
        figs.append(f'<div{basis}><div class="fv">{num(affected)}</div><div class="fl">{esc(label.capitalize())}{esc(since)}</div></div>')
    if impact.get("projected_next_hour") is not None:
        figs.append(f'<div><div class="fv">~{num(impact["projected_next_hour"])}</div>'
                    f'<div class="fl">More in the next hour at this rate</div></div>')
    if figs:
        out.append(f'<div class="figs" style="grid-template-columns:repeat({len(figs)},minmax(0,1fr))">{"".join(figs)}</div>')
    kv = []
    biz = impact.get("business") or {}
    if biz:
        tier = biz.get("tier", biz.get("criticality"))
        kv.append(("Business service", " · ".join(x for x in (f"<b>{esc(biz.get('display_name'))}</b>" if biz.get("display_name") else "",
                                                                  f"tier {esc(tier)}" if tier else "",
                                                                  esc(biz.get("owner_team"))) if x)))

    def svcs(items: list) -> str:
        out_ = []
        for x in items:
            name, detail = _svc_item(x)
            rel = x.get("relation") if isinstance(x, dict) else ""
            out_.append(f'<span title="{esc(detail)}" style="white-space:nowrap">{svc_label(name)}'
                        f'{f" <span class=muted>{esc(rel)}</span>" if rel else ""}</span>')
        return ", ".join(out_)
    if impact.get("affected_services"):
        kv.append(("Already affected", svcs(impact["affected_services"])))
    if impact.get("at_risk_services"):
        kv.append(("At risk next", svcs(impact["at_risk_services"])))
    prec = impact.get("precedent") or {}
    if prec:
        mttr = f"took {float(prec['minutes_to_resolve']):.0f} min to resolve" if prec.get("minutes_to_resolve") else ""
        happened = prec.get("what_happened") or prec.get("impact") or ""
        fixed = prec.get("resolution") or ""
        tip = " ".join(x for x in (happened, f"Fixed by: {fixed}" if fixed else "") if x)
        kv.append(("Precedent", f'<span title="{esc(tip)}">{cite_chip(prec.get("incident"))} {esc(prec.get("title"))}</span>'
                   + (f'<div class="muted" style="font-size:12px;margin-top:2px">{esc(mttr)}'
                      f'{" · fixed by: " + esc(fixed[:120]) + ("…" if len(fixed) > 120 else "") if fixed else ""}</div>'
                      if mttr or fixed else "")))
    if impact.get("progression"):
        kv.append(("If it continues", f'<span class="ink2">{rich(impact["progression"], targets, bare=False)}</span>'))
    if kv:
        out.append('<div class="kv">' + "".join(f'<div class="k">{k}</div><div class="v">{v}</div>' for k, v in kv) + "</div>")
    points = [p for p in impact.get("points") or [] if p]
    if points and not kv:
        out.append('<ul class="bul">' + "".join(f"<li>{rich(p, targets, bare=False)}</li>" for p in points) + "</ul>")
    foot = []
    if impact.get("basis"):
        foot.append(f"Counted as {esc(impact['basis'])}")
    if impact.get("first_seen"):
        foot.append(f"first seen {esc(hhmm(impact['first_seen'], True))} UTC")
    foot.append("computed live when this page loaded")
    out.append(f'<div class="foot">{icon("schedule")}{" · ".join(foot)}</div>')
    return "".join(out) or None


def blast_radius(corr: dict[str, Any] | None, colors: dict[str, str], targets: set[str] | None = None) -> str | None:
    """Origin service → affected services as a path. Solid links follow a shared trace id (proven); dashed links
    are probable (errors close in time along a known dependency)."""
    corr = corr or {}
    hops = corr.get("hops") or []
    if len(hops) < 2:
        return None
    method = corr.get("method")
    origin = corr.get("origin") or hops[0].get("service")
    t0 = next((_secs(h.get("first_error")) for h in hops if h.get("service") == origin), None)
    parts = []
    for i, h in enumerate(hops):
        svc = h.get("service", "?")
        is_origin = svc == origin
        if i:
            link = h.get("link") or ("time+dependency" if method == "time+dependency" else "trace")
            prob = link != "trace"
            dt = ""
            t = _secs(h.get("first_error"))
            delta = h.get("offset_s")
            if delta is None and t is not None and t0 is not None:
                delta = t - t0
            if delta is not None:
                delta = float(delta)
                dt = "+0 s" if round(delta) == 0 else f"{'+' if delta > 0 else '−'}{_dur(abs(round(delta)))}"
            label = "trace" if not prob else "probable"
            tip = ("Proven: the same request (trace id) failed in both services" if not prob else
                   "Probable, not proven: errors started close in time along a known dependency")
            if h.get("timing_note"):
                tip += ". " + str(h["timing_note"])
            parts.append(f'<div class="link{" prob" if prob else ""}" title="{esc(tip)}"><div class="lt0">{esc(dt)}</div>'
                         f'<div class="ln2"></div><div class="ah"></div><div class="lt">{esc(label)}</div></div>')
        rel = h.get("relation") or ("origin" if is_origin else "")
        rel_txt = {"origin": "Likely origin", "this service": "This service", "caller": "Caller",
                   "callee": "Callee", "shared trace": "Shared trace"}.get(rel, "Likely origin" if is_origin else "Affected")
        if h.get("distance") is not None and not is_origin:
            rel_txt += f" · {h['distance']} hop{'s' if h['distance'] != 1 else ''}"

        color = colors.get(svc, T["ink_3"])
        ev = cites((h.get("evidence") or [])[:2], targets) if h.get("evidence") else ""
        top = h.get("top_cluster")
        tnote = (f'<div class="tnote">{icon("history")}{esc(h["timing_note"])}</div>' if h.get("timing_note") else "")
        parts.append(
            f'<div class="hop{" origin" if is_origin else ""}"><div class="rel">{esc(rel_txt)}</div>'
            f'<div class="node"><span class="dot" style="border-color:{color}"></span><span class="name">{esc(svc)}</span></div>'
            f'<div class="info"><span class="t">{esc(h.get("first_error") or "–")}</span> <span class="d">first error</span>'
            f'<br>{platform_badge(h.get("source_type"))} {num(h.get("errors"))} errors'
            f'{f"<br><span class=d>top</span> <span class=mono>{esc(top)}</span>" if top else ""}'
            f'{tnote}</div>'
            f'{f"<div class=ev>{ev}</div>" if ev else ""}</div>')
    note = corr.get("note")
    if not note:
        plats = ", ".join(PLATFORM_LABEL.get(p, p) for p in corr.get("platforms") or [])
        note = (f"Followed {num(corr.get('traces'))} shared trace id(s) across {plats or 'the connected platforms'}. "
                "Services are ordered by where errors appear first in each request.")
    key = ('<div class="pathkey"><span><i class="k1"></i>Same trace id (proven)</span>'
           '<span><i class="k2"></i>Probable: errors close in time along a known dependency</span>'
           '<span>Times: first error per service, UTC; offsets relative to the origin</span></div>')
    return f'<div class="path">{"".join(parts)}</div>{key}<div class="foot">{icon("info")}{esc(note)}</div>'


def _secs(hms: str | None) -> int | None:
    if not hms:
        return None
    m = re.match(r"^(\d{1,2}):(\d{2}):(\d{2})", str(hms))
    if not m:
        ts = parse_ts(hms)
        return None if ts is None else ts.hour * 3600 + ts.minute * 60 + ts.second
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _dur(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s" if seconds % 60 else f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


# ---------------------------------------------------------------------------------------------
# Charts (Altair). One axis, thin marks, validated palette, Inter.
# ---------------------------------------------------------------------------------------------

def _x(title: str | None = None, domain: list | None = None) -> alt.X:
    scale = alt.Scale(type="utc", domain=domain) if domain else alt.Scale(type="utc")
    return alt.X("time:T", title=title, scale=scale,
                 axis=alt.Axis(format="%H:%M", grid=False, domainColor=BASELINE, tickColor=BASELINE,
                               labelColor=INK_SECONDARY, labelFont="Inter", labelFontSize=11, tickCount=8,
                               labelFlush=True))


def _y(title: str, top: float) -> alt.Y:
    return alt.Y("errors:Q", title=title, scale=alt.Scale(domain=[0, top], nice=False),
                 axis=alt.Axis(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY,
                               titleColor=INK_SECONDARY, tickCount=4, labelFont="Inter", titleFont="Inter",
                               titleFontWeight=500, titleFontSize=11, labelFontSize=11, format=",d"))


def _nice_top(v: float) -> float:
    if v <= 0:
        return 5
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000):
        if v / step <= 5:
            return float(step * (int(v / step) + 1))
    return v * 1.2


def _complete_minutes(timeline: dict[str, Any]) -> tuple[pd.DataFrame, list[str]]:
    pts = pd.DataFrame(timeline.get("points") or [])
    if pts.empty:
        return pts, []
    pts["time"] = pd.to_datetime(pts["time"], utc=True)
    # complete minutes only: the minute in progress would show a false drop to zero at the right edge
    end = pd.to_datetime(timeline["end"], utc=True).floor("min") - pd.Timedelta(minutes=1)
    full = pd.date_range(pd.to_datetime(timeline["start"], utc=True).ceil("min"), end, freq="min")
    services = sorted(pts["service"].unique())
    grid = pd.MultiIndex.from_product([full, services], names=["time", "service"])
    pts = pts.groupby(["time", "service"], as_index=True)["errors"].sum().reindex(grid, fill_value=0).reset_index()
    return pts, services


def error_rate_chart(timeline: dict[str, Any], colors: dict[str, str], height: int = 210) -> alt.LayerChart | None:
    """Errors per minute by service: deploy markers, direct end labels (with leader lines when ends
    converge), legend, and a hover crosshair with every service's value."""
    pts, services = _complete_minutes(timeline)
    if pts.empty or pts["errors"].sum() == 0:
        return None
    top = _nice_top(float(pts["errors"].max()))
    domain = [s for s in colors if s in services] or services
    color = alt.Color("service:N", title=None, scale=alt.Scale(domain=domain, range=[colors.get(s, SERIES[0]) for s in domain]),
                      legend=alt.Legend(orient="top", direction="horizontal", labelColor=INK, labelFont="Inter",
                                        labelFontSize=12, symbolType="stroke", symbolStrokeWidth=2.5, symbolSize=180,
                                        offset=6, padding=0, labelLimit=200))
    y = _y("Errors / min", top)
    base = alt.Chart(pts).encode(x=_x(), y=y, color=color)
    lines = base.mark_line(strokeWidth=2, interpolate="monotone", strokeCap="round", strokeJoin="round")
    # end labels: spread apart by at least one label height; a short leader joins label and line end
    last_t = pts["time"].max()
    last = pts[pts["time"] == last_t].sort_values("errors", ascending=False).reset_index(drop=True)
    plot_h = max(height - 30, 60)
    gap = top * 15 / plot_h
    ys: list[float] = []
    for v in last["errors"]:
        ys.append(min(float(v), ys[-1] - gap) if ys else float(v))
    if ys and ys[-1] < gap * 0.4:
        shift = gap * 0.4 - ys[-1]
        ys = [v + shift for v in ys]
    last["label_y"] = ys
    leaders = alt.Chart(last).mark_rule(strokeWidth=1, color=BASELINE, x2Offset=7).encode(
        x=_x(), x2="time:T", y=alt.Y("errors:Q", scale=alt.Scale(domain=[0, top], nice=False)), y2="label_y:Q")
    labels = alt.Chart(last).mark_text(align="left", dx=10, fontSize=11, font="Inter", color=INK_SECONDARY).encode(
        x=_x(), y=alt.Y("label_y:Q", scale=alt.Scale(domain=[0, top], nice=False)), text="service:N")
    ends = alt.Chart(last).mark_point(filled=True, size=44, stroke="white", strokeWidth=2, opacity=1).encode(
        x=_x(), y=y, color=color)
    hover = alt.selection_point(nearest=True, on="pointerover", fields=["time"], empty=False)
    wide = pts.pivot_table(index="time", columns="service", values="errors", fill_value=0).reset_index()
    tips = [alt.Tooltip("time:T", title="Minute (UTC)", format="%H:%M", formatType="utc")] + [
        alt.Tooltip(f"{s}:Q", title=s, format=",d") for s in services]
    hit = alt.Chart(wide).mark_rule(strokeWidth=16, opacity=0).encode(x=_x(), tooltip=tips).add_params(hover)
    cross = alt.Chart(wide).mark_rule(color=BASELINE, strokeWidth=1).encode(x=_x()).transform_filter(hover)
    dots = base.mark_point(filled=True, size=60, stroke="white", strokeWidth=2, opacity=1).transform_filter(hover)
    layers = [lines, leaders, labels, ends, cross, dots, hit]
    deps = pd.DataFrame(timeline.get("deployments") or [])
    if not deps.empty:
        deps["time"] = pd.to_datetime(deps["time"], utc=True)
        deps["label"] = deps.apply(lambda r: f"{r['service']} {r['version']} deployed {r['time']:%H:%M}", axis=1)
        rule = alt.Chart(deps).mark_rule(color=INK_SECONDARY, strokeDash=[6, 4], strokeWidth=1.5).encode(
            x=_x(), tooltip=[alt.Tooltip("label:N", title="Deployment")])
        text = alt.Chart(deps).mark_text(align="right", dx=-6, dy=2, baseline="top", color=INK_SECONDARY, font="Inter",
                                         fontSize=11).encode(x=_x(), y=alt.value(0), text="label:N")
        layers = [rule, text] + layers
    return (alt.layer(*layers).properties(height=height, padding={"left": 4, "right": 110, "top": 4, "bottom": 2})
            .configure_view(strokeWidth=0).configure(font="Inter", background=T["surface"]))


def release_chart(timeline: dict[str, Any], service: str, deploy_time: str, version: str, color: str,
                  rate_before: float | None, rate_after: float | None, after_minutes: float = 15,
                  compare_minutes: int = 15, height: int = 170) -> alt.LayerChart | None:
    """Before/after view for one deployment: the service's errors per minute around the deploy, the two
    comparison windows as neutral bands titled with their average rates, shown as dashed reference lines."""
    pts, _ = _complete_minutes(timeline)
    if pts.empty:
        return None
    pts = pts[pts["service"] == service]
    dt = pd.to_datetime(deploy_time, utc=True)
    b0, a1 = dt - pd.Timedelta(minutes=compare_minutes), dt + pd.Timedelta(minutes=after_minutes)
    lo = b0 - pd.Timedelta(minutes=3)
    hi = max(a1 + pd.Timedelta(minutes=3), pts["time"].max()) if not pts.empty else a1
    pts = pts[(pts["time"] >= lo) & (pts["time"] <= hi)]
    if pts.empty:
        return None
    top = _nice_top(max(float(pts["errors"].max()), float(rate_after or 0), float(rate_before or 0), 1.0))
    dom = [lo.isoformat(), hi.isoformat()]
    def _avg(v: float | None) -> str:
        return f" · avg {float(v):.1f}/min" if v is not None else ""

    # The average rates are named in the band titles; the dashed rules show them on the plot without
    # text sitting on top of the line.
    bands = pd.DataFrame([{"start": b0, "end": dt, "label": f"Before · {compare_minutes} min{_avg(rate_before)}"},
                          {"start": dt, "end": a1, "label": f"After · {after_minutes:g} min{_avg(rate_after)}"}])
    band_rect = alt.Chart(bands).mark_rect(color=WASH, opacity=1).encode(
        x=alt.X("start:T", scale=alt.Scale(type="utc", domain=dom), axis=None), x2="end:T")
    band_txt = alt.Chart(bands).mark_text(align="left", baseline="top", dx=6, dy=4, fontSize=10.5, font="Inter",
                                          fontWeight=600, color=INK_SECONDARY).encode(
        x=alt.X("start:T", scale=alt.Scale(type="utc", domain=dom)), y=alt.value(0), text="label:N")
    y = _y("Errors / min", top)
    line = alt.Chart(pts).mark_line(strokeWidth=2, color=color, interpolate="monotone").encode(
        x=_x(domain=dom), y=y, tooltip=[alt.Tooltip("time:T", title="Minute (UTC)", format="%H:%M", formatType="utc"),
                                        alt.Tooltip("errors:Q", title="Errors", format=",d")])
    hit = alt.Chart(pts).mark_point(size=180, opacity=0).encode(
        x=_x(domain=dom), y=y, tooltip=[alt.Tooltip("time:T", title="Minute (UTC)", format="%H:%M", formatType="utc"),
                                        alt.Tooltip("errors:Q", title="Errors", format=",d")])
    refs = []
    for (s, e, v) in ((b0, dt, rate_before), (dt, a1, rate_after)):
        if v is not None:
            refs.append({"start": s, "end": e, "errors": float(v)})
    layers = [band_rect, band_txt, line]
    if refs:
        rdf = pd.DataFrame(refs)
        layers.append(alt.Chart(rdf).mark_rule(strokeDash=[6, 4], strokeWidth=1.5, color=INK_SECONDARY).encode(
            x=alt.X("start:T", scale=alt.Scale(type="utc", domain=dom)), x2="end:T",
            y=alt.Y("errors:Q", scale=alt.Scale(domain=[0, top], nice=False)),
            tooltip=[alt.Tooltip("errors:Q", title="Average errors / min", format=".1f")]))
    dep = pd.DataFrame([{"time": dt, "label": f"{version} deployed {dt:%H:%M}"}])
    layers.append(alt.Chart(dep).mark_rule(color=INK, strokeWidth=1.5).encode(x=_x(domain=dom)))
    layers.append(alt.Chart(dep).mark_text(align="left", baseline="bottom", dx=5, fontSize=11, font="Inter",
                                           fontWeight=600, color=INK).encode(
        x=_x(domain=dom), y=alt.value(height - 26), text="label:N"))
    layers.append(hit)
    return (alt.layer(*layers).properties(height=height, padding={"left": 4, "right": 8, "top": 2, "bottom": 2})
            .configure_view(strokeWidth=0).configure(font="Inter", background=T["surface"]))


def bar_chart(df: pd.DataFrame, x: str, y: str, title_x: str, height: int | None = None,
              fmt: str = ",.0f", sort: bool = True) -> alt.LayerChart:
    """Single-series horizontal bars with value labels at the tip (no legend for one series)."""
    height = height or 30 * len(df) + 34
    top = float(df[x].max() or 1) * 1.16
    base = alt.Chart(df).encode(
        y=alt.Y(f"{y}:N", sort="-x" if sort else None, title=None,
                axis=alt.Axis(labelColor=INK, domain=False, ticks=False, labelLimit=240, labelFont="Inter",
                              labelFontSize=12, labelPadding=8)),
        x=alt.X(f"{x}:Q", title=title_x, scale=alt.Scale(domain=[0, top], nice=False),
                axis=alt.Axis(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY,
                              titleColor=INK_SECONDARY, tickCount=4, labelFont="Inter", titleFont="Inter",
                              titleFontWeight=500, titleFontSize=11, labelFontSize=11, format="~s")),
        tooltip=[alt.Tooltip(f"{y}:N", title=y), alt.Tooltip(f"{x}:Q", title=title_x, format=fmt)])
    bars = base.mark_bar(color=SERIES[0], cornerRadiusEnd=4, size=16)
    text = base.mark_text(align="left", dx=5, color=INK, fontSize=11.5, font="Inter").encode(
        text=alt.Text(f"{x}:Q", format=fmt))
    return (bars + text).properties(height=height).configure_view(strokeWidth=0).configure(font="Inter", background=T["surface"])


# ---------------------------------------------------------------------------------------------
# Incident workspace: routing, SLA risk, novelty, similar incidents, Kubernetes, source links
# ---------------------------------------------------------------------------------------------

QUEUE = {  # routing queue -> (tone, icon, label); follows the confidence band that picks the queue
    "act": ("good", "bolt", "Act now"),
    "review": ("warning", "rate_review", "L2/L3 review"),
    "sme": ("accent", "school", "SME queue"),
    "pending": ("neutral", "hourglass_empty", "Analysing"),
}
SLA = {  # SLA risk -> (tone, icon, label)
    "on track": ("good", "check_circle", "On track"),
    "at risk": ("warning", "schedule", "At risk"),
    "likely breach": ("critical", "alarm", "Likely breach"),
}
NOVELTY = {  # novelty -> (tone, icon, label)
    "new": ("accent", "fiber_new", "Never seen before"),
    "new_since_deploy": ("accent", "new_releases", "New since the release"),
    "new_known": ("outline", "history", "Known error, first seen today"),
    "known": ("outline", "history", "Seen before"),
}


def fmt_minutes(m: Any) -> str:
    """Minutes as 42 min / 3.2 h / 1.5 days (same wording as the API's summaries)."""
    try:
        m = float(m)
    except (TypeError, ValueError):
        return "–"
    if m < 90:
        return f"{m:.0f} min"
    if m < 48 * 60:
        return f"{m / 60:.1f} h"
    return f"{m / 1440:.1f} days"


def queue_chip(queue: str | None, label: str | None = None) -> str:
    tone, ic, lab = QUEUE.get(queue or "", ("neutral", "help", queue or "Unrouted"))
    return chip(label or lab, tone, ic, title="Routed by confidence: high → act now, medium → L2/L3 review, low → SME")


def sla_chip(status: str | None) -> str:
    if status not in SLA:
        return ""
    tone, ic, lab = SLA[status]
    return chip(lab, tone, ic, title="Predicted against the resolution target for this severity")


def novelty_chip(status: str | None) -> str:
    if status not in NOVELTY:
        return ""
    tone, ic, lab = NOVELTY[status]
    return chip(lab, tone, ic)


def novelty_tag(row: dict[str, Any]) -> str:
    """Small tag for the 'first seen' cell: NEW (never seen, no known-error match) beats 'since 2.3.1'."""
    nov = row.get("novelty")
    if nov == "new":
        return ' <span class="tag solid" title="Never seen before and no known-error match: look at this first">New</span>'
    if row.get("new_since_deploy") or nov == "new_since_deploy":
        ver = row.get("deploy_version")
        return (f' <span class="tag" title="First seen with {esc(ver or "the new version")}">'
                f'{esc("since " + ver) if ver else "since deploy"}</span>')
    return ""


def sla_panel(sla: dict[str, Any] | None) -> str:
    """Age so far (solid) plus the expected remaining fix time (hatched) against the target (marker)."""
    if not sla or sla.get("target_minutes") is None:
        return '<div class="why">No SLA target configured for this severity.</div>'
    target = float(sla.get("target_minutes") or 0)
    age = float(sla.get("age_minutes") or 0)
    rest = float(sla.get("expected_fix_minutes") or 0)
    scale = max(target, age + rest, 1.0) * 1.06
    status = sla.get("status")
    cls = {"at risk": " at-risk", "likely breach": " breach"}.get(status, "")
    breach = hhmm(sla.get("breach_at"))
    bar = (f'<div class="slabar{cls}" role="img" aria-label="Open {fmt_minutes(age)}, about {fmt_minutes(rest)} more expected, '
           f'target {fmt_minutes(target)}"><div class="age" style="width:{age / scale * 100:.1f}%"></div>'
           f'<div class="rest" style="left:{age / scale * 100:.1f}%;width:{rest / scale * 100:.1f}%"></div>'
           f'<div class="tgt" style="left:{target / scale * 100:.1f}%"><b>target {esc(fmt_minutes(target))}</b></div></div>')
    leg = (f'<div class="slaleg"><span><i class="a"></i>open {esc(fmt_minutes(age))}</span>'
           f'<span><i class="e"></i>about {esc(fmt_minutes(rest))} more expected</span>'
           f'<span class="muted">breach at {esc(breach)} UTC</span></div>')
    factors = "".join(f'<span class="factor">{esc(f.get("factor"))} <b>{esc(f.get("effect"))}</b></span>'
                      for f in sla.get("factors") or [])
    basis = f'<div class="foot">Expected fix time: {esc(sla.get("basis") or "–")}.</div>' if sla.get("basis") else ""
    return bar + leg + (f'<div class="factors">{factors}</div>' if factors else "") + basis


def decision_strip(routing: dict[str, Any] | None, sla: dict[str, Any] | None, novelty: dict[str, Any] | None,
                   similar: dict[str, Any] | None) -> str | None:
    """Who acts, will it breach, have we seen it: the three questions a shift lead asks first."""
    if not (routing or sla or novelty):
        return None
    r = routing or {}
    who = (f'<div><div class="dh">{icon("assignment_ind")}Who acts<span class="r">{queue_chip(r.get("queue"), r.get("label"))}'
           f'</span></div><div class="big">{esc(r.get("who") or "Unassigned")}</div>'
           f'<div class="why">{esc(r.get("why") or "")}</div></div>')
    s = sla or {}
    risk = (f'<div><div class="dh">{icon("timer")}SLA risk<span class="r">{sla_chip(s.get("status"))}</span></div>'
            f'{sla_panel(sla)}</div>')
    n = novelty or {}
    seen = f'<div class="why">{esc(n.get("text") or "")}</div>'
    if similar and similar.get("count"):
        med = similar.get("median_minutes")
        seen += (f'<div class="foot">Fixed <b>{num(similar["count"])}</b> time{"s" if similar["count"] != 1 else ""} before'
                 f'{"; median fix " + esc(fmt_minutes(med)) if med is not None else ""}. Closest: '
                 f'{cite_chip(similar.get("closest"))}</div>')
    elif n:
        seen += '<div class="foot">No similar resolved incident with a close match.</div>'
    hrs = n.get("first_seen_hours")
    age = f'First seen {fmt_minutes(float(hrs) * 60)} ago' if hrs is not None else ""
    nov = (f'<div><div class="dh">{icon("travel_explore")}Seen before?<span class="r">{novelty_chip(n.get("status"))}'
           f'</span></div><div class="big">{esc(age)}</div>{seen}</div>')
    return f'<div class="decide">{who}{risk}{nov}</div>'


def deployment_marker(text: str | None, dep: dict[str, Any] | None = None) -> str | None:
    if not text:
        return None
    meta_txt = ""
    if dep and dep.get("time"):
        meta_txt = f'<span class="meta">{esc(dep.get("source") or "")} · {esc(hhmm(dep.get("time")))} UTC</span>'
    return f'<div class="depmark">{icon("rocket_launch")}<div>{esc(text)}</div>{meta_txt}</div>'


def similar_summary(similar: dict[str, Any] | None) -> str:
    """Figures above the similar-incident list: how often it was fixed and how long the fix took."""
    if not similar or not similar.get("count"):
        return ""
    lo, hi, med = similar.get("min_minutes"), similar.get("max_minutes"), similar.get("median_minutes")
    rng = f"{fmt_minutes(lo)} – {fmt_minutes(hi)}" if lo is not None and hi is not None and lo != hi else "–"
    return (f'<div class="simsum"><div><div class="fv">{num(similar["count"])}</div><div class="fl">times fixed before</div></div>'
            f'<div><div class="fv">{esc(fmt_minutes(med)) if med is not None else "–"}</div><div class="fl">median fix time</div></div>'
            f'<div><div class="fv" style="font-size:13.5px;padding-top:3px">{esc(rng)}</div><div class="fl">fastest – slowest</div></div>'
            f'</div>')


K8S_EVENT = {"OOMKilled": ("critical", "memory"), "CrashLoopBackOff": ("critical", "sync_problem"),
             "Restart": ("serious", "restart_alt"), "Probe failed": ("warning", "monitor_heart"),
             "Evicted": ("serious", "logout"), "ImagePull": ("warning", "cloud_download"),
             "Started": ("neutral", "play_circle")}


def k8s_panel(k8s: dict[str, Any] | None, targets: set[str] | None = None) -> str | None:
    """Pods, restarts and OOMKilled events around the incident. None when the logs carry no Kubernetes fields."""
    if not k8s or not k8s.get("available"):
        return None
    pods = k8s.get("pods") or []
    rows = "".join(
        f'<tr><td class="pod">{esc(p.get("pod"))}<div class="muted" style="font-family:var(--font-ui);font-size:11px">'
        f'{esc(" · ".join(x for x in (p.get("namespace"), p.get("node"), p.get("version")) if x))}</div></td>'
        f'<td class="n">{num(p.get("errors"))}</td><td class="n">{num(p.get("restarts"))}</td>'
        f'<td class="n">{(chip(str(p.get("oomkilled")), "critical", "memory") if p.get("oomkilled") else "0")}</td></tr>'
        for p in pods)
    table_html = (f'<table class="k8s"><thead><tr><th>Pod</th><th class="n">Errors</th><th class="n">Restarts</th>'
                  f'<th class="n">OOM</th></tr></thead><tbody>{rows}</tbody></table>') if pods else ""
    evs = []
    for e in (k8s.get("events") or [])[:8]:
        tone, ic = K8S_EVENT.get(e.get("kind"), ("neutral", "info"))
        evs.append(f'<div class="kev"><span class="t">{esc(hhmm(e.get("ts"), True))}</span>'
                   f'<span>{chip(e.get("kind") or "Event", tone, ic)}</span>'
                   f'<span class="msg">{esc(e.get("pod") or "")} {cite_chip(e.get("id"), targets) if e.get("id") else ""}'
                   f'<br>{esc((e.get("message") or "")[:160])}</span></div>')
    figs = (f'<div class="factors" style="margin:0 0 4px 0">'
            f'<span class="factor">namespaces <b>{esc(", ".join(k8s.get("namespaces") or []) or "–")}</b></span>'
            f'<span class="factor">restarts <b>{num(k8s.get("restarts"))}</b></span>'
            f'<span class="factor">OOMKilled <b>{num(k8s.get("oomkilled"))}</b></span></div>')
    return (f'<div class="why" style="font-size:12.5px;color:var(--ink-2);margin-bottom:8px">{esc(k8s.get("summary") or "")}</div>'
            + figs + table_html
            + (f'<div class="eyebrow" style="margin:12px 0 2px 0">Events</div>{"".join(evs)}' if evs else ""))


def _safe_url(url: str | None) -> str | None:
    u = str(url or "")
    return u if u.startswith(("https://", "http://")) else None


def source_link(link: dict[str, Any] | None) -> str:
    """'Open in Splunk' when the source has a web URL, otherwise 'Copy SPL' with the query shown."""
    if not link:
        return ""
    plat, lang, q = esc(link.get("platform") or "source"), esc(link.get("language") or "query"), link.get("query") or ""
    url = _safe_url(link.get("url"))
    if url:
        return (f'<a class="srcl" href="{esc(url)}" target="_blank" rel="noopener noreferrer" title="{esc(q)}">'
                f'{icon("open_in_new")}Open in {plat}</a>')
    return (f'<button type="button" class="srcl" data-copy="{esc(q)}" title="Copy the {lang} query: {esc(q)}">'
            f'{icon("content_copy")}<span>Copy {lang}</span></button>')


_HTML_JS = """
export default function(component) {
  const { data, parentElement } = component;
  let root = parentElement.querySelector(':scope > .ela-html');
  if (!root) { root = document.createElement('div'); root.className = 'ela-html'; parentElement.appendChild(root); }
  if (root.getAttribute('data-sig') !== data.sig) { root.innerHTML = data.html; root.setAttribute('data-sig', data.sig); }
  root.querySelectorAll('[data-copy]').forEach((b) => {
    b.onclick = async (e) => {
      e.preventDefault();
      const text = b.getAttribute('data-copy');
      try { await navigator.clipboard.writeText(text); }
      catch (err) {
        const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); } finally { ta.remove(); }
      }
      const lab = b.querySelector('span'); if (!lab) return;
      const was = lab.textContent; lab.textContent = 'Copied'; setTimeout(() => { lab.textContent = was; }, 1400);
    };
  });
}
"""
try:
    _HTML = st.components.v2.component("ela_html_copy", js=_HTML_JS, isolate_styles=False)
except Exception:  # noqa: BLE001
    _HTML = None


def html_with_copy(markup: str, key: str) -> None:
    """Like st.html, but buttons with data-copy="text" copy that text. Every value in ``markup`` must be escaped
    (this path is not sanitised)."""
    if _HTML is None:
        st.html(markup)
        return
    _HTML(data={"html": markup, "sig": str(abs(hash(markup)))}, key=key)


# ---------------------------------------------------------------------------------------------
# Operations overview, queues, reports
# ---------------------------------------------------------------------------------------------

# One sequential hue (the first chart series, light to dark) for counts; status colours stay for status.
SEQ = ["#e3eefb", "#c2dbf6", "#94bff0", "#5f9ee6", "#2f7bd6", "#1b57a8"]
DIM_LABEL = {"client": "Client", "service": "Application", "env": "Environment", "cloud": "Cloud"}


def _bin(v: float, top: float) -> int:
    return min(len(SEQ) - 1, max(0, int((v / top) * len(SEQ) - 1e-9))) if top > 0 else 0


def heatmap_html(hm: dict[str, Any], buckets: list[str], width_minutes: float) -> str:
    """Rows x time buckets, darker = more ERROR+ events; the count is printed in each cell."""
    rows = hm.get("rows") or []
    top = float(hm.get("max") or 0) or max((max(r.get("counts") or [0]) for r in rows), default=0)
    n = len(buckets)
    every = 1 if n <= 12 else 2 if n <= 24 else 4
    span = fmt_minutes(width_minutes)
    head = '<span></span>' + "".join(
        f'<span class="hh{"" if i % every == 0 else " skip"}">{esc(hhmm(b))}</span>' for i, b in enumerate(buckets)) \
        + '<span class="hh" style="text-align:right;padding-right:2px">Total</span>'
    body = []
    for r in rows:
        cells = []
        for i, v in enumerate(r.get("counts") or []):
            when = f"{hhmm(buckets[i])} UTC, {span}" if i < n else ""
            if not v:
                cells.append(f'<span class="c z" title="{esc(r.get("label"))} · {esc(when)} · no errors">·</span>')
                continue
            k = _bin(v, top)
            cells.append(f'<span class="c{" dk" if k >= 3 else ""}" style="background:{SEQ[k]}" '
                         f'title="{esc(r.get("label"))} · {esc(when)} · {v:,} errors">{compact(v)}</span>')
        fatal = chip(f'{num(r["critical"])} fatal', "critical", "dangerous", title="FATAL events in the window") \
            if r.get("critical") else ""
        body.append(f'<span class="hl" title="{esc(r.get("label"))}">{esc(r.get("label"))}</span>{"".join(cells)}'
                    f'<span class="tt">{fatal}{num(r.get("total"))}</span>')
    steps = [top * i / len(SEQ) for i in range(len(SEQ))]
    ramp = "".join(f'<span><i style="background:{c}"></i>{compact(round(lo)) if i else "1"}</span>'
                   for i, (c, lo) in enumerate(zip(SEQ, steps, strict=True)))
    legend = (f'<div class="hmleg"><span>ERROR+ events per {esc(span)}</span><span class="ramp">{ramp}</span>'
              f'<span>darker = more errors · hover a cell for the exact count</span></div>')
    return f'<div class="hm" style="--cols:{n}" role="table">{head}{"".join(body)}</div>{legend}'


def stacked_time_bars(df: pd.DataFrame, order: list[str], colors: list[str], height: int = 220,
                      bar_minutes: float = 5) -> alt.Chart:
    """Stacked bars over time, one y-axis, legend on top (two or more series from the categorical palette)."""
    top = _nice_top(float(df.groupby("time")["errors"].sum().max() or 0))
    size = 14 if bar_minutes <= 5 else 18
    return alt.Chart(df).mark_bar(size=size, cornerRadiusTopLeft=2, cornerRadiusTopRight=2).encode(
        x=_x(), y=_y("Events", top),
        color=alt.Color("kind:N", scale=alt.Scale(domain=order, range=colors), sort=order,
                        legend=alt.Legend(orient="top", title=None, labelFont="Inter", labelFontSize=12,
                                          labelColor=INK, symbolType="square", direction="horizontal")),
        order=alt.Order("rank:Q"),
        tooltip=[alt.Tooltip("time:T", title="From (UTC)", format="%H:%M"), alt.Tooltip("kind:N", title="Errors"),
                 alt.Tooltip("errors:Q", title="Events", format=",d")],
    ).properties(height=height).configure_view(strokeWidth=0).configure(font="Inter", background=T["surface"])


def sla_tiles(sla: dict[str, Any]) -> str:
    """On track / at risk / likely breach as status tiles: icon + label + count, tinted only when non-zero."""
    tiles = []
    for key, status in (("on_track", "on track"), ("at_risk", "at risk"), ("likely_breach", "likely breach")):
        tone, ic, lab = SLA[status]
        bg, bd, ink = TONES[tone]
        n = int(sla.get(key) or 0)
        tiles.append(f'<div class="stile{" zero" if not n and key != "on_track" else ""}" '
                     f'style="background:{bg};border-color:{bd}"><div class="l" style="color:{ink}">{icon(ic)}{lab}</div>'
                     f'<div class="v">{num(n)}</div><div class="c">open incident{"s" if n != 1 else ""}</div></div>')
    return f'<div class="stiles">{"".join(tiles)}</div>'


def aging_list(items: list[dict[str, Any]], colors: dict[str, str] | None = None) -> str:
    rows = []
    for a in items:
        rows.append(f'<div class="irow"><span>{sev_chip(a.get("severity"))}</span>'
                    f'<div><div class="t"><span class="mono">{esc(a.get("cluster_id"))}</span> · {esc(a.get("service"))}'
                    f'{" · " + esc(a["client"]) if a.get("client") else ""}</div>'
                    f'<div class="m">{esc((a.get("template") or "")[:110])}</div>'
                    f'<div class="m">{esc((a.get("summary") or "").replace("->", "→"))}</div></div>'
                    f'<div class="r"><span class="age">{esc(fmt_minutes(a.get("age_minutes")))}</span>'
                    f'{sla_chip(a.get("status"))}</div></div>')
    return f'<div class="ilist">{"".join(rows)}</div>'


def narrative(text: str | None, by: str | None, generated_at: str | None = None) -> str:
    """The report's opening summary; says whether a model wrote it or it was assembled from the evidence."""
    paras = "".join(f"<p>{rich(p.strip(), bare=False)}</p>" for p in str(text or "").split("\n\n") if p.strip())
    who = by or "evidence"
    label = f"Written by {who[4:]}" if who.startswith("llm:") else "Assembled from the evidence · no LLM"
    when = f" · generated {esc(hhmm(generated_at))} UTC" if generated_at else ""
    return (f'<div class="narr">{paras or "<p>No summary.</p>"}<div class="by">{icon("psychology")}'
            f'{esc(label)}{when}</div></div>')


# ---------------------------------------------------------------------------------------------
# Insights charts
# ---------------------------------------------------------------------------------------------

def _legend_top() -> alt.Legend:
    return alt.Legend(orient="top", title=None, labelFont="Inter", labelFontSize=12, labelColor=INK, direction="horizontal")


def grouped_hbars(df: pd.DataFrame, cat: str, series: str, value: str, order: list[str], title_x: str,
                  fmt: str = ",.0f") -> alt.Chart:
    """Horizontal bars, one group per category and one bar per series (categorical palette, legend on top)."""
    top = float(df[value].max() or 1) * 1.18
    n = df[cat].nunique()
    base = alt.Chart(df).encode(
        y=alt.Y(f"{cat}:N", title=None, axis=alt.Axis(labelColor=INK, domain=False, ticks=False, labelLimit=220,
                                                         labelFont="Inter", labelFontSize=12, labelPadding=8)),
        yOffset=alt.YOffset(f"{series}:N", sort=order),
        x=alt.X(f"{value}:Q", title=title_x, scale=alt.Scale(domain=[0, top], nice=False),
                axis=alt.Axis(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY, titleColor=INK_SECONDARY,
                              tickCount=4, labelFont="Inter", titleFont="Inter", titleFontWeight=500, titleFontSize=11,
                              labelFontSize=11)),
        color=alt.Color(f"{series}:N", scale=alt.Scale(domain=order, range=SERIES[:len(order)]), sort=order,
                        legend=_legend_top()),
        tooltip=[alt.Tooltip(f"{cat}:N", title=cat), alt.Tooltip(f"{series}:N", title="Measure"),
                 alt.Tooltip(f"{value}:Q", title=title_x, format=fmt)])
    bars = base.mark_bar(cornerRadiusEnd=3, height=12)
    text = base.mark_text(align="left", dx=4, color=INK, fontSize=11, font="Inter").encode(text=alt.Text(f"{value}:Q", format=fmt))
    return (bars + text).properties(height=max(90, 44 * n + 30)).configure_view(strokeWidth=0) \
        .configure(font="Inter", background=T["surface"])


def pct_lines(df: pd.DataFrame, order: list[str], height: int = 220) -> alt.Chart:
    """Daily rates (0-100 %) as lines with points; one y-axis, legend on top."""
    enc_x = alt.X("day:T", title=None, axis=alt.Axis(format="%d %b", grid=False, domainColor=BASELINE, tickColor=BASELINE,
                                                     labelColor=INK_SECONDARY, labelFont="Inter", labelFontSize=11,
                                                     tickCount=min(8, max(1, df["day"].nunique()))))
    enc_y = alt.Y("rate:Q", title="Share of rated guides", scale=alt.Scale(domain=[0, 1]),
                  axis=alt.Axis(format="%", gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY,
                                titleColor=INK_SECONDARY, tickCount=5, labelFont="Inter", titleFont="Inter",
                                titleFontWeight=500, titleFontSize=11, labelFontSize=11))
    color = alt.Color("measure:N", scale=alt.Scale(domain=order, range=SERIES[:len(order)]), sort=order, legend=_legend_top())
    tip = [alt.Tooltip("day:T", title="Day", format="%d %b %Y"), alt.Tooltip("measure:N", title="Measure"),
           alt.Tooltip("rate:Q", title="Rate", format=".0%"), alt.Tooltip("rated:Q", title="Rated", format=",d")]
    base = alt.Chart(df).encode(x=enc_x, y=enc_y, color=color, tooltip=tip)
    return (base.mark_line(strokeWidth=2) + base.mark_point(filled=True, size=55)).properties(height=height) \
        .configure_view(strokeWidth=0).configure(font="Inter", background=T["surface"])


def calibration_chart(df: pd.DataFrame, order: list[str], height: int = 240) -> alt.LayerChart:
    """Average confidence (x) against the share accepted (y) per band and day; the diagonal is perfect calibration."""
    ax = dict(gridColor=GRID, domain=False, ticks=False, labelColor=INK_SECONDARY, titleColor=INK_SECONDARY, tickCount=5,
              labelFont="Inter", titleFont="Inter", titleFontWeight=500, titleFontSize=11, labelFontSize=11, format="%")
    diag = alt.Chart(pd.DataFrame({"x": [0, 1], "y": [0, 1]})).mark_line(color=BASELINE, strokeDash=[4, 4]).encode(
        x=alt.X("x:Q", scale=alt.Scale(domain=[0, 1])), y=alt.Y("y:Q", scale=alt.Scale(domain=[0, 1])))
    pts = alt.Chart(df).mark_circle(opacity=0.9, stroke="#ffffff", strokeWidth=1).encode(
        x=alt.X("avg_confidence:Q", title="Average confidence of the guides", scale=alt.Scale(domain=[0, 1]),
                axis=alt.Axis(**ax)),
        y=alt.Y("accepted_rate:Q", title="Share accepted", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(**ax)),
        size=alt.Size("rated:Q", legend=None, scale=alt.Scale(range=[60, 420])),
        color=alt.Color("Band:N", scale=alt.Scale(domain=order, range=SERIES[:len(order)]), sort=order, legend=_legend_top()),
        tooltip=[alt.Tooltip("day:T", title="Day", format="%d %b %Y"), alt.Tooltip("Band:N"),
                 alt.Tooltip("avg_confidence:Q", title="Average confidence", format=".2f"),
                 alt.Tooltip("accepted_rate:Q", title="Accepted", format=".0%"), alt.Tooltip("rated:Q", title="Rated")])
    note = alt.Chart(pd.DataFrame({"x": [0.97], "y": [0.9], "t": ["perfect calibration"]})).mark_text(
        align="right", color=INK_SECONDARY, fontSize=10.5, font="Inter", angle=0).encode(x="x:Q", y="y:Q", text="t:N")
    return (diag + note + pts).properties(height=height).configure_view(strokeWidth=0) \
        .configure(font="Inter", background=T["surface"])


# ---------------------------------------------------------------------------------------------
# Unified timeline (every service and platform in one sequence)
# ---------------------------------------------------------------------------------------------

RELATION = {  # relation -> (colour, label); origin and caller reuse the service map's origin / affected colours
    "origin": ("#dc3c3d", "Origin"), "this service": (T["accent"], "This service"), "caller": ("#f18a59", "Caller"),
    "callee": ("#8f8a7e", "Callee"), "shared trace": ("#6a4ce2", "Shared trace"), "related": ("#b8b3a8", "Related"),
}


def _offset(sec: Any) -> str:
    try:
        s_ = float(sec)
    except (TypeError, ValueError):
        return ""
    if s_ < 60:
        return f"+{s_:.0f} s"
    return f"+{fmt_minutes(s_ / 60)}"


def timeline_html(tl: dict[str, Any], targets: set[str] | None = None, colors: dict[str, str] | None = None,
                  limit: int | None = None) -> tuple[str, bool]:
    """Vertical list of log bursts, deployments and Kubernetes events. Returns (markup, has_copy_buttons)."""
    entries = tl.get("entries") or []
    shown = entries[:limit] if limit else entries
    rows, has_links = [], False
    for e in shown:
        kind = e.get("kind") or "log"
        col, rel = RELATION.get(e.get("relation") or "", ("#b8b3a8", (e.get("relation") or "related").title()))
        head = [svc_label(e.get("service") or "", colors)] if e.get("service") else []
        head.append(chip(rel, "outline", title="How this service relates to the incident"))
        if kind == "deploy":
            head.insert(0, chip("Deployment", "accent", "rocket_launch"))
        elif kind == "k8s":
            head.insert(0, chip("Kubernetes", "neutral", "deployed_code"))
        if e.get("source_type"):
            head.append(f'<span class="pbadge">{esc(PLATFORM_LABEL.get(e["source_type"], e["source_type"]))}</span>')
        if e.get("level") and kind == "log":
            head.append(f'<span class="lvl lvl-{esc(e["level"])}" style="font-size:11px">{esc(e["level"])}</span>')
        if e.get("id"):
            head.append(cite_chip(e["id"], targets))
        burst = ""
        if (e.get("count") or 1) > 1:
            span = f'{hhmm(e.get("ts"), True)}–{hhmm(e.get("last_ts"), True)}' if e.get("last_ts") else ""
            burst = f'<div class="burst"><b>×{num(e["count"])}</b>{", " + esc(span) if span else ""}' \
                    f'{" · " + esc(e["cluster_id"]) if e.get("cluster_id") else ""}</div>'
        link = source_link(e.get("link")) if e.get("link") else ""
        has_links = has_links or bool(link)
        rows.append(f'<div class="ute {esc(kind)}"><div class="tm">{esc(hhmm(e.get("ts"), True))}'
                    f'<small>{esc(_offset(e.get("offset_s")))}</small></div>'
                    f'<span class="dot" style="background:{col}" title="{esc(rel)}"></span>'
                    f'<div class="bd"><div class="hd">{"".join(head)}</div><div class="tx">{esc(e.get("text") or "")}</div>'
                    f'{burst}</div><div>{link}</div></div>')
    used = [r for r in RELATION if any(e.get("relation") == r for e in entries)]
    leg = '<div class="utl-leg">' + "".join(f'<span><i style="background:{RELATION[r][0]}"></i>{RELATION[r][1]}</span>'
                                            for r in used) + "</div>"
    return f'{leg}<div class="utl">{"".join(rows)}</div>', has_links
