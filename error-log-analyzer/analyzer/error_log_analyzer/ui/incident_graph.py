"""Interactive incident graph (Neo4j Browser style) for the resolution guide's blast radius.

Drawn in a sandboxed iframe with plain JavaScript and SVG: no CDN and no extra package, so it works offline.
Nodes are labelled circles (Service, ErrorTemplate, Platform, Deployment, KBArticle, Incident); relationships are
typed arrows. Drag a node to move it (it stays where it is dropped; double-click releases it), scroll to zoom,
drag the background to pan, click a node or relationship to see its properties.
"""

from __future__ import annotations

import html
import json
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from error_log_analyzer.incident_graph import to_cypher

_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<style>
@font-face{font-family:Inter;font-weight:400;src:url(/app/static/fonts/inter/inter-latin-400-normal.woff2) format('woff2')}
@font-face{font-family:Inter;font-weight:500;src:url(/app/static/fonts/inter/inter-latin-500-normal.woff2) format('woff2')}
@font-face{font-family:Inter;font-weight:600;src:url(/app/static/fonts/inter/inter-latin-600-normal.woff2) format('woff2')}
@font-face{font-family:Inter;font-weight:700;src:url(/app/static/fonts/inter/inter-latin-700-normal.woff2) format('woff2')}
@font-face{font-family:'JetBrains Mono';font-weight:500;src:url(/app/static/fonts/jetbrains-mono/jetbrains-mono-latin-500-normal.woff2) format('woff2')}
:root{--ink:#1b1a17;--ink2:#55524a;--ink3:#736f66;--line:#e4e1d9;--line2:#d2cec4;--accent:#2d47c2;--red:#dc3c3d}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:transparent;color:var(--ink);
  font-family:Inter,'Segoe UI',system-ui,-apple-system,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{position:relative;height:100%;border:1px solid var(--line);border-radius:12px;overflow:hidden;
  background-color:#fbfaf7;background-image:radial-gradient(#e6e3da 1px,transparent 1px);background-size:18px 18px}
.bar{position:absolute;left:0;right:0;top:0;z-index:3;display:flex;gap:6px;align-items:center;flex-wrap:wrap;
  padding:8px 10px;border-bottom:1px solid var(--line);background:rgba(255,255,255,.96)}
.chip{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 9px;border-radius:999px;font-size:11.5px;
  font-weight:600;border:1px solid transparent;cursor:pointer;user-select:none;white-space:nowrap}
.chip .n{font-weight:500;opacity:.8}
.chip.off{opacity:.35}
.rel{border-radius:4px;background:#f0eee8;color:var(--ink2);border-color:var(--line);
  font-family:'JetBrains Mono',ui-monospace,Consolas,monospace;font-size:10.5px;font-weight:500}
.sep{width:1px;height:18px;background:var(--line);margin:0 2px}
.sp{flex:1}
.badge{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 8px;border-radius:6px;font-size:11px;
  font-weight:600;border:1px solid}
.badge.proven{background:#fdecec;border-color:#f4c4c4;color:#a12626}
.badge.probable{background:#fdf5dc;border-color:#efd995;color:#7a5a00}
.btn{font:inherit;font-size:11.5px;font-weight:600;color:var(--ink2);background:#fff;border:1px solid var(--line2);
  border-radius:6px;height:24px;padding:0 9px;cursor:pointer}
.btn:hover{border-color:#a9a497;color:var(--ink)}
.btn:focus-visible,.chip:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
svg{position:absolute;inset:0;width:100%;height:100%;cursor:grab;touch-action:none}
svg.panning{cursor:grabbing}
.node{cursor:pointer;outline:none}
.node:focus-visible{outline:2px dashed #2d47c2;outline-offset:6px}
.node text{pointer-events:none}
.edge{cursor:pointer}
.dim{opacity:.16}
.insp{position:absolute;z-index:3;right:10px;top:50px;width:272px;max-height:calc(100% - 60px);overflow:auto;
  background:#fff;border:1px solid var(--line);border-radius:10px;
  box-shadow:0 6px 20px rgba(27,26,23,.08),0 1px 3px rgba(27,26,23,.06);font-size:12px}
.insp.hidden{display:none}
.insp .h{display:flex;align-items:center;gap:7px;padding:9px 10px 9px 12px;border-bottom:1px solid var(--line)}
.insp .h .t{font-weight:700;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.insp .x{border:0;background:none;color:var(--ink3);font-size:16px;cursor:pointer;line-height:1;padding:2px 4px}
.insp table{width:100%;border-collapse:collapse}
.insp td{padding:5px 12px;border-bottom:1px solid #f0eee8;vertical-align:top;line-height:1.35;overflow-wrap:anywhere}
.insp td.k{width:1%;white-space:nowrap;color:var(--ink3);font-family:'JetBrains Mono',ui-monospace,Consolas,monospace;font-size:10.5px;
  padding-top:6px}
.insp .p{padding:10px 12px;color:var(--ink2);line-height:1.45}
.insp .cy{margin:0 12px 10px;padding:7px 8px;background:#f5f4f0;border-radius:6px;
  font-family:'JetBrains Mono',ui-monospace,Consolas,monospace;font-size:10.5px;color:var(--ink2);overflow-wrap:anywhere}
.legend{position:absolute;z-index:2;left:10px;bottom:10px;display:flex;gap:12px;flex-wrap:wrap;align-items:center;
  max-width:calc(100% - 300px);padding:6px 10px;background:rgba(255,255,255,.94);border:1px solid var(--line);
  border-radius:8px;font-size:11px;color:var(--ink2)}
.legend span{display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
.legend svg{position:static;width:auto;height:auto;cursor:default}
.tip{position:absolute;z-index:4;pointer-events:none;background:#1b1a17;color:#fff;font-size:11px;padding:4px 7px;
  border-radius:5px;white-space:nowrap;display:none}
</style></head>
<body>
<div class="wrap" id="wrap">
  <svg id="svg" role="img" aria-label="__ARIA__">
    <defs id="defs"></defs>
    <g id="vp"><g id="edges"></g><g id="elabels"></g><g id="nodes"></g></g>
  </svg>
  <div class="bar" id="bar"></div>
  <div class="insp" id="insp"></div>
  <div class="legend" id="legend"></div>
  <div class="tip" id="tip"></div>
</div>
<script>
(function(){
"use strict";
const G = __GRAPH__;
const LABEL = {
  // node labels take the UI's categorical chart palette (red and orange stay reserved for failure status)
  Service:      {fill:"#257de0", stroke:"#1a5fae", text:"#ffffff", r:34},
  ErrorTemplate:{fill:"#6a4ce2", stroke:"#4e33b8", text:"#ffffff", r:31},
  Platform:     {fill:"#00b894", stroke:"#008a6e", text:"#053b2f", r:25},
  Deployment:   {fill:"#f2a600", stroke:"#b97f00", text:"#3d2a00", r:28},
  KBArticle:    {fill:"#008a17", stroke:"#006611", text:"#ffffff", r:26},
  Incident:     {fill:"#ee7fac", stroke:"#c95a88", text:"#4a1029", r:26}
};
const STATUS = {
  origin:   {ring:"#dc3c3d", w:4,   dash:"",    badge:"ORIGIN"},
  affected: {ring:"#f18a59", w:3,   dash:"",    badge:"AFFECTED"},
  failing:  {ring:"#f18a59", w:3,   dash:"",    badge:"FAILING"},
  at_risk:  {ring:"#d99a00", w:2.5, dash:"5 4", badge:"AT RISK"},
  no_errors:{ring:null,      w:0,   dash:"",    badge:"NO ERRORS SEEN"}
};
const REL_LEN = {CALLS:185, PROPAGATES_TO:185, RAISED:118, LOGGED_IN:112, DEPLOYED_TO:125, FIRST_SEEN_AFTER:150,
                 MATCHES:140, ROLLBACK_WITH:120, SIMILAR_TO:145, RESOLVED_WITH:130};
const NS = "http://www.w3.org/2000/svg";
const $ = id => document.getElementById(id);
const svg = $("svg"), vp = $("vp"), gE = $("edges"), gL = $("elabels"), gN = $("nodes");
const el = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; };
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

// ---- model ------------------------------------------------------------------------------------------
let seed = 7; for (const n of G.nodes) for (const ch of n.id) seed = (seed * 31 + ch.charCodeAt(0)) >>> 0;
const rnd = () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
  t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const nodes = G.nodes.map(n => Object.assign({}, n, {r: (LABEL[n.label]||LABEL.Platform).r +
  (n.props.focus && n.label === "ErrorTemplate" ? 5 : 0), x:0, y:0, vx:0, vy:0, fixed:false}));
const byId = {}; nodes.forEach(n => byId[n.id] = n);
const edges = G.edges.filter(e => byId[e.source] && byId[e.target]).map(e => Object.assign({}, e,
  {s: byId[e.source], t: byId[e.target]}));
const pairCount = {}, pairIdx = {};
edges.forEach(e => { const k = [e.source, e.target].sort().join("|"); pairCount[k] = (pairCount[k]||0) + 1; });
edges.forEach(e => { const k = [e.source, e.target].sort().join("|"); pairIdx[k] = (pairIdx[k]||0);
  e.k = pairCount[k]; e.i = pairIdx[k]++; e.flip = e.source > e.target ? -1 : 1; });
const nbr = {}; nodes.forEach(n => nbr[n.id] = new Set([n.id]));
edges.forEach(e => { nbr[e.source].add(e.target); nbr[e.target].add(e.source); });

// layout targets: services left to right along the call chain (callers left, callees right),
// error templates and the release in a row below, knowledge and platforms in a row below that
const origin = nodes.find(n => n.props.status === "origin") || nodes.find(n => n.props.focus && n.label === "Service") || nodes[0];
const rank = {}; rank[origin.id] = 0; let queue = [origin.id];
while (queue.length) { const id = queue.shift();
  for (const e of edges) { if (e.type !== "CALLS" && e.type !== "PROPAGATES_TO") continue;
    const callerToCallee = e.type === "CALLS" ? 1 : -1;  // failure travels callee -> caller
    if (e.source === id && rank[e.target] === undefined) { rank[e.target] = rank[id] + callerToCallee; queue.push(e.target); }
    if (e.target === id && rank[e.source] === undefined) { rank[e.source] = rank[id] - callerToCallee; queue.push(e.source); } } }
const BAND = {Service:-150, ErrorTemplate:20, Deployment:20, Platform:190, KBArticle:190, Incident:190};
const COL = 235;
const anchorX = n => { if (n.label === "Service") return (rank[n.id] || 0) * COL;
  const svc = edges.find(e => (e.target === n.id || e.source === n.id) && (e.s.label === "Service" || e.t.label === "Service"));
  if (svc) { const o = svc.s.label === "Service" ? svc.s : svc.t; return (rank[o.id] || 0) * COL; }
  return 0; };
nodes.forEach(n => { n.tx = anchorX(n); n.ty = BAND[n.label] || 0; n.x = n.tx + (rnd() - .5) * 120; n.y = n.ty + (rnd() - .5) * 60; });

function tick(alpha) {
  for (let i = 0; i < nodes.length; i++) { const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) { const b = nodes[j];
      let dx = b.x - a.x, dy = b.y - a.y, d2 = dx*dx + dy*dy;
      if (d2 < .01) { dx = rnd() - .5; dy = rnd() - .5; d2 = dx*dx + dy*dy; }
      const d = Math.sqrt(d2), rep = 5200 * alpha * ((a.r + b.r) / 60) / d2;
      let fx = dx / d * rep, fy = dy / d * rep;
      const min = a.r + b.r + 44;
      if (d < min) { const push = (min - d) / d * .5; fx += dx * push; fy += dy * push; }
      a.vx -= fx; a.vy -= fy; b.vx += fx; b.vy += fy; } }
  for (const e of edges) { const dx = e.t.x - e.s.x, dy = e.t.y - e.s.y, d = Math.sqrt(dx*dx + dy*dy) || 1;
    const f = (d - (REL_LEN[e.type] || 135) - (e.s.r + e.t.r) * .4) * .03 * alpha;
    const fx = dx / d * f, fy = dy / d * f; e.s.vx += fx; e.s.vy += fy; e.t.vx -= fx; e.t.vy -= fy; }
  for (const n of nodes) {
    const sx = n.label === "Service" ? .09 : .02;
    n.vx += (n.tx - n.x) * sx * alpha; n.vy += (n.ty - n.y) * .07 * alpha;
    if (n.fixed) { n.vx = n.vy = 0; continue; }
    n.vx *= .58; n.vy *= .58; n.x += n.vx; n.y += n.vy; }
}
function settle(iter) { for (let k = 0; k < iter; k++) tick(Math.max(.02, 1 - k / iter)); }
settle(520);

// ---- drawing ------------------------------------------------------------------------------------------
const MARK = {grey:"#a39f94", red:"#dc3c3d", amber:"#d99a00"};
for (const k in MARK) { const m = el("marker", {id:"m-"+k, viewBox:"0 0 10 10", refX:"9", refY:"5",
  markerWidth:"9", markerHeight:"9", markerUnits:"userSpaceOnUse", orient:"auto-start-reverse"}, $("defs"));
  el("path", {d:"M0,0 L10,5 L0,10 z", fill:MARK[k]}, m); }
function edgeStyle(e) {
  if (e.type === "PROPAGATES_TO") return {c:MARK.red, w:2.6, dash:e.style === "probable" ? "7 5" : "", m:"red", lc:"#a12626"};
  if (e.type === "CALLS") return {c:"#8f8a7e", w:1.6, dash:"", m:"grey", lc:"#55524a"};
  return {c:"#b8b3a8", w:1.3, dash:"", m:"grey", lc:"#736f66"};
}
const eEls = edges.map(e => { const st = edgeStyle(e);
  const g = el("g", {class:"edge"}, gE);
  const hit = el("path", {fill:"none", stroke:"transparent", "stroke-width":"12"}, g);
  const p = el("path", {fill:"none", stroke:st.c, "stroke-width":st.w, "stroke-dasharray":st.dash,
    "marker-end":"url(#m-"+st.m+")"}, g);
  const t = el("text", {"font-size":"9.5", "font-weight":"600", "text-anchor":"middle", fill:st.lc,
    "font-family":"'JetBrains Mono',ui-monospace,Consolas,monospace", "letter-spacing":".02em",
    stroke:"#fbfaf7", "stroke-width":"4", "paint-order":"stroke", "stroke-linejoin":"round"}, gL);
  t.textContent = e.type;
  g.addEventListener("click", ev => { ev.stopPropagation(); select({edge:e}); });
  g.addEventListener("mouseenter", () => highlight(null, e));
  g.addEventListener("mouseleave", () => highlight(null));
  return {e, g, p, hit, t}; });

function wrapCaption(text, maxW, maxLines) {
  const parts = String(text).split(/(?<=[-_:@ ])/); const lines = []; let cur = "";
  const fits = s => s.length * 6.4 <= maxW;
  for (const part of parts) { if (!cur || fits(cur + part)) cur += part; else { lines.push(cur); cur = part; } }
  if (cur) lines.push(cur);
  if (lines.length > maxLines) { lines.length = maxLines; lines[maxLines - 1] = lines[maxLines - 1].replace(/.?$/, "…"); }
  return lines;
}
const sub = n => { const p = n.props;
  if (n.label === "ErrorTemplate") return [p.severity, p.events != null ? p.events + " events" : null].filter(Boolean).join(" · ");
  if (n.label === "Deployment") return [p.service, p.deployed_at ? String(p.deployed_at).slice(11, 16) : null].filter(Boolean).join(" · ");
  if (n.label === "Service" && p.display_name && p.tier) return "tier " + p.tier;
  return ""; };
const nEls = nodes.map(n => { const L = LABEL[n.label] || LABEL.Platform, S = STATUS[n.props.status];
  const g = el("g", {class:"node", tabindex:"0", role:"button", "aria-label": n.label + " " + n.caption}, gN);
  el("title", {}, g).textContent = n.label + ": " + n.caption + (n.props.title ? " · " + n.props.title : "") +
    (n.props.template ? " · " + n.props.template : "");
  if (n.props.focus && n.label === "ErrorTemplate")
    el("circle", {r:n.r + 11, fill:"none", stroke:"#2d47c2", "stroke-width":"1.6", "stroke-dasharray":"3 3"}, g);
  if (S && S.ring) el("circle", {r:n.r + 6, fill:"none", stroke:S.ring, "stroke-width":S.w, "stroke-dasharray":S.dash}, g);
  const faded = n.props.status === "no_errors";
  el("circle", {r:n.r, fill:L.fill, stroke:L.stroke, "stroke-width":"2", opacity: faded ? .5 : 1}, g);
  const lines = wrapCaption(n.caption, n.r * 2 - 10, 3);
  const fs = lines.length > 2 ? 9.5 : 10.5;
  const t = el("text", {"text-anchor":"middle", fill: faded ? "#1b1a17" : L.text, "font-size":fs, "font-weight":"600"}, g);
  lines.forEach((ln, i) => { const ts = el("tspan", {x:"0", y: ((i - (lines.length - 1) / 2) * (fs + 1.5) + fs * .36).toFixed(1)}, t);
    ts.textContent = ln; });
  let y = n.r + (S && S.ring ? 19 : 15);
  if (S && S.badge) { const b = el("text", {y:y, "text-anchor":"middle", "font-size":"9", "font-weight":"700",
      "letter-spacing":".06em", fill: S.ring || "#736f66"}, g); b.textContent = S.badge; y += 12; }
  const s = sub(n);
  if (s) { const st = el("text", {y:y, "text-anchor":"middle", "font-size":"10", fill:"#55524a",
      stroke:"#fbfaf7", "stroke-width":"3", "paint-order":"stroke"}, g); st.textContent = s; }
  g.addEventListener("pointerdown", ev => startDrag(ev, n));
  g.addEventListener("dblclick", ev => { ev.stopPropagation(); n.fixed = false; reheat(.4); });
  g.addEventListener("mouseenter", () => highlight(n.id));
  g.addEventListener("mouseleave", () => highlight(null));
  g.addEventListener("keydown", ev => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select({node:n}); } });
  return {n, g}; });

function curve(e) {
  const sx = e.s.x, sy = e.s.y, tx = e.t.x, ty = e.t.y, dx = tx - sx, dy = ty - sy, d = Math.hypot(dx, dy) || 1;
  const off = (e.k > 1 ? (e.i - (e.k - 1) / 2) * 44 : 0) * e.flip;
  const cx = (sx + tx) / 2 - dy / d * off, cy = (sy + ty) / 2 + dx / d * off;
  const u1 = Math.hypot(cx - sx, cy - sy) || 1, u2 = Math.hypot(tx - cx, ty - cy) || 1;
  const pad = n => n.r + (STATUS[n.props.status] && STATUS[n.props.status].ring ? 8 : 2);
  const x1 = sx + (cx - sx) / u1 * pad(e.s), y1 = sy + (cy - sy) / u1 * pad(e.s);
  const x2 = tx - (tx - cx) / u2 * (pad(e.t) + 1), y2 = ty - (ty - cy) / u2 * (pad(e.t) + 1);
  return {x1, y1, cx, cy, x2, y2};
}
function render() {
  for (const {n, g} of nEls) g.setAttribute("transform", "translate(" + n.x.toFixed(1) + "," + n.y.toFixed(1) + ")");
  for (const {e, p, hit, t} of eEls) { const c = curve(e);
    const d = "M" + c.x1.toFixed(1) + "," + c.y1.toFixed(1) + " Q" + c.cx.toFixed(1) + "," + c.cy.toFixed(1) + " " +
              c.x2.toFixed(1) + "," + c.y2.toFixed(1);
    p.setAttribute("d", d); hit.setAttribute("d", d);
    const mx = .25 * c.x1 + .5 * c.cx + .25 * c.x2, my = .25 * c.y1 + .5 * c.cy + .25 * c.y2;
    let ang = Math.atan2(c.y2 - c.y1, c.x2 - c.x1) * 180 / Math.PI; if (ang > 90) ang -= 180; if (ang < -90) ang += 180;
    t.setAttribute("transform", "translate(" + mx.toFixed(1) + "," + my.toFixed(1) + ") rotate(" + ang.toFixed(1) + ")");
    t.setAttribute("y", "-4");
    const len = Math.hypot(c.x2 - c.x1, c.y2 - c.y1); t.style.display = len < e.type.length * 6.2 + 10 ? "none" : ""; }
}

// ---- view: zoom, pan, fit -----------------------------------------------------------------------------
let view = {k:1, x:0, y:0};
const applyView = () => vp.setAttribute("transform", "translate(" + view.x + "," + view.y + ") scale(" + view.k + ")");
function fit() {
  const W = svg.clientWidth, H = svg.clientHeight, top = $("bar").offsetHeight + 8, right = inspOpen ? 292 : 12,
        bottom = $("legend").offsetHeight + 18;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const n of nodes) { x0 = Math.min(x0, n.x - n.r - 30); x1 = Math.max(x1, n.x + n.r + 30);
    y0 = Math.min(y0, n.y - n.r - 14); y1 = Math.max(y1, n.y + n.r + 36); }
  const aw = W - right - 12, ah = H - top - bottom;
  view.k = Math.max(.35, Math.min(1.35, Math.min(aw / (x1 - x0), ah / (y1 - y0))));
  view.x = 12 + (aw - (x1 - x0) * view.k) / 2 - x0 * view.k;
  view.y = top + (ah - (y1 - y0) * view.k) / 2 - y0 * view.k;
  applyView();
}
const toWorld = (cx, cy) => { const r = svg.getBoundingClientRect();
  return {x:(cx - r.left - view.x) / view.k, y:(cy - r.top - view.y) / view.k}; };
svg.addEventListener("wheel", ev => { ev.preventDefault(); const r = svg.getBoundingClientRect();
  const k = Math.max(.3, Math.min(3, view.k * Math.exp(-ev.deltaY * .0015)));
  const px = ev.clientX - r.left, py = ev.clientY - r.top;
  view.x = px - (px - view.x) * k / view.k; view.y = py - (py - view.y) * k / view.k; view.k = k; applyView(); },
  {passive:false});
let pan = null;
svg.addEventListener("pointerdown", ev => { if (ev.target.closest(".node,.edge")) return;
  pan = {x:ev.clientX, y:ev.clientY, vx:view.x, vy:view.y, moved:false}; svg.classList.add("panning");
  svg.setPointerCapture(ev.pointerId); });
svg.addEventListener("pointermove", ev => { if (!pan) return;
  if (Math.abs(ev.clientX - pan.x) + Math.abs(ev.clientY - pan.y) > 3) pan.moved = true;
  view.x = pan.vx + ev.clientX - pan.x; view.y = pan.vy + ev.clientY - pan.y; applyView(); });
svg.addEventListener("pointerup", () => { if (pan && !pan.moved) select(null); pan = null; svg.classList.remove("panning"); });

// ---- drag nodes, animate the layout -------------------------------------------------------------------
let alpha = 0, raf = 0;
function loop() { tick(alpha); render(); alpha *= .94; raf = alpha > .004 ? requestAnimationFrame(loop) : 0; }
function reheat(a) { alpha = Math.max(alpha, a); if (!raf) raf = requestAnimationFrame(loop); }
function startDrag(ev, n) {
  ev.stopPropagation(); const g = ev.currentTarget; g.setPointerCapture(ev.pointerId);
  const start = toWorld(ev.clientX, ev.clientY), ox = n.x - start.x, oy = n.y - start.y; let moved = false;
  const wasFixed = n.fixed;
  const move = e => { const w = toWorld(e.clientX, e.clientY);
    if (!moved && Math.hypot(w.x - start.x, w.y - start.y) < 3) return;
    moved = true; n.fixed = true; n.x = w.x + ox; n.y = w.y + oy; reheat(.18); };
  const up = () => { g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up);
    if (!moved) { n.fixed = wasFixed; select({node:n}); } };
  g.addEventListener("pointermove", move); g.addEventListener("pointerup", up);
}

// ---- highlight and inspector ----------------------------------------------------------------------------
let selected = null, labelFilter = null;
function highlight(center, edge) {
  // hover wins; otherwise the selection; otherwise the label filter; otherwise everything is lit
  if (!center && !edge && selected) { center = selected.node ? selected.node.id : null; edge = selected.edge || null; }
  let keep = null, edgeOn = () => true;
  if (center) { keep = nbr[center]; edgeOn = e => e.source === center || e.target === center; }
  else if (edge) { keep = new Set([edge.source, edge.target]); edgeOn = e => e === edge; }
  else if (labelFilter) { keep = new Set(nodes.filter(n => n.label === labelFilter).map(n => n.id)); edgeOn = () => false; }
  for (const {n, g} of nEls) g.classList.toggle("dim", !!keep && !keep.has(n.id));
  for (const {e, g, t} of eEls) { const on = !keep || edgeOn(e); g.classList.toggle("dim", !on); t.classList.toggle("dim", !on); }
}
const pretty = k => k.replace(/_/g, " ");
const fmt = v => typeof v === "boolean" ? (v ? "yes" : "no") : String(v);
const STATUS_TEXT = {origin:"origin: fails first", affected:"affected: fails after the origin", failing:"failing",
  at_risk:"at risk: calls a failing service", no_errors:"no errors seen in the analyzed logs"};
let inspOpen = false;
const insp = $("insp");
function chipFor(label) { const L = LABEL[label] || LABEL.Platform;
  return '<span class="chip" style="background:' + L.fill + ';color:' + L.text + ';cursor:default">' + esc(label) + '</span>'; }
function overview() {
  const counts = {}; edges.forEach(e => counts[e.type] = (counts[e.type] || 0) + 1);
  const o = nodes.find(n => n.props.status === "origin");
  return '<div class="h"><span class="t">Incident graph</span><button class="x" title="Hide" data-x>&times;</button></div>' +
    '<div class="p">' + nodes.length + ' nodes, ' + edges.length + ' relationships' +
    (o ? '. Origin: <b>' + esc(o.caption) + '</b>' : '') + '.<br>' + esc(G.note || "") + '</div>' +
    '<table>' + Object.keys(counts).map(k => '<tr><td class="k">:' + esc(k) + '</td><td>' + counts[k] + '</td></tr>').join("") +
    '</table><div class="p" style="color:#736f66">Click a node or relationship to see its properties. Drag nodes to ' +
    'move them, double-click to release, scroll to zoom, drag the background to pan.</div>';
}
function select(sel) {
  selected = sel; inspOpen = true; insp.classList.remove("hidden");
  if (!sel) { insp.innerHTML = overview(); }
  else if (sel.node) { const n = sel.node, p = Object.assign({}, n.props); delete p.focus;
    if (p.status) p.status = STATUS_TEXT[p.status] || p.status;
    insp.innerHTML = '<div class="h">' + chipFor(n.label) + '<span class="t" title="' + esc(n.caption) + '">' +
      esc(n.caption) + '</span><button class="x" title="Hide" data-x>&times;</button></div><table>' +
      Object.keys(p).map(k => '<tr><td class="k">' + esc(pretty(k)) + '</td><td>' + esc(fmt(p[k])) + '</td></tr>').join("") +
      '<tr><td class="k">id</td><td>' + esc(n.id) + '</td></tr></table>'; }
  else { const e = sel.edge, p = Object.assign({style: e.style}, e.props);
    insp.innerHTML = '<div class="h"><span class="chip rel" style="cursor:default">' + esc(e.type) +
      '</span><span class="t"></span><button class="x" title="Hide" data-x>&times;</button></div>' +
      '<div class="cy">(' + esc(e.s.caption) + ')-[:' + esc(e.type) + ']-&gt;(' + esc(e.t.caption) + ')</div><table>' +
      Object.keys(p).map(k => '<tr><td class="k">' + esc(pretty(k)) + '</td><td>' + esc(fmt(p[k])) + '</td></tr>').join("") +
      '</table>'; }
  const x = insp.querySelector("[data-x]");
  if (x) x.addEventListener("click", () => { inspOpen = false; insp.classList.add("hidden"); });
  highlight(null);
}

// ---- top bar and legend ---------------------------------------------------------------------------------
const bar = $("bar");
const labelCounts = {}; nodes.forEach(n => labelCounts[n.label] = (labelCounts[n.label] || 0) + 1);
Object.keys(LABEL).filter(l => labelCounts[l]).forEach(l => { const L = LABEL[l];
  const c = document.createElement("span"); c.className = "chip"; c.tabIndex = 0; c.title = "Highlight " + l + " nodes";
  c.style.background = L.fill; c.style.color = L.text; c.innerHTML = esc(l) + ' <span class="n">' + labelCounts[l] + '</span>';
  const toggle = () => { labelFilter = labelFilter === l ? null : l; selected = null;
    bar.querySelectorAll(".chip[data-l]").forEach(x => x.classList.toggle("off", !!labelFilter && x.dataset.l !== labelFilter));
    highlight(null); };
  c.dataset.l = l; c.addEventListener("click", toggle);
  c.addEventListener("keydown", ev => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); } });
  bar.appendChild(c); });
bar.insertAdjacentHTML("beforeend", '<span class="sp"></span>');
if (G.method === "trace" || G.method === "trace+time")
  bar.insertAdjacentHTML("beforeend", '<span class="badge proven" title="' + esc(G.note || "") + '">Proven by shared trace ids</span>');
else if (G.method === "time+dependency")
  bar.insertAdjacentHTML("beforeend", '<span class="badge probable" title="' + esc(G.note || "") + '">Probable: timing and CMDB</span>');
const mkBtn = (label, fn, title) => { const b = document.createElement("button"); b.className = "btn"; b.textContent = label;
  b.title = title; b.addEventListener("click", fn); bar.appendChild(b); };
mkBtn("Fit", fit, "Fit the graph to the view");
mkBtn("Re-layout", () => { nodes.forEach(n => n.fixed = false); settle(260); render(); fit(); }, "Release all nodes and lay out again");
mkBtn("Details", () => { if (inspOpen) { inspOpen = false; insp.classList.add("hidden"); } else select(selected); },
  "Show or hide the properties panel");

const lg = $("legend");
const ring = (c, w, dash, fade) => '<svg width="18" height="18"><circle cx="9" cy="9" r="6" fill="' + (fade ? "#bcd6f5" : "#257de0") +
  '" stroke="' + (c || "none") + '" stroke-width="' + w + '" stroke-dasharray="' + dash + '"/></svg>';
const line = (c, dash, w) => '<svg width="26" height="10"><line x1="1" y1="5" x2="25" y2="5" stroke="' + c + '" stroke-width="' + w +
  '" stroke-dasharray="' + dash + '"/></svg>';
lg.innerHTML = '<span>' + ring("#dc3c3d", 2.5, "") + 'Origin</span><span>' + ring("#f18a59", 2.2, "") + 'Affected</span>' +
  '<span>' + ring("#d99a00", 2, "2 2") + 'At risk</span><span>' + ring(null, 0, "", true) + 'No errors seen</span>' +
  '<span>' + line("#dc3c3d", "", 2.4) + 'Failure path, proven</span><span>' + line("#dc3c3d", "6 4", 2.4) + 'Probable</span>' +
  '<span>' + line("#8f8a7e", "", 1.6) + 'Calls (CMDB)</span>';

render(); insp.innerHTML = overview(); insp.classList.add("hidden"); inspOpen = false;
insp.addEventListener("click", ev => { if (ev.target.matches("[data-x]")) { inspOpen = false; insp.classList.add("hidden"); } });
fit();
window.addEventListener("resize", fit);
})();
</script>
</body></html>
"""


def graph_html(graph: dict[str, Any], height: int = 580) -> str:
    """The standalone HTML document for one incident graph (also used to screenshot it)."""
    data = json.dumps(graph, default=str).replace("</", "<\\/")
    origin = next((n["caption"] for n in graph.get("nodes", []) if n.get("props", {}).get("status") == "origin"), None)
    aria = (f"Incident graph with {len(graph.get('nodes', []))} nodes and {len(graph.get('edges', []))} relationships"
            + (f"; origin {origin}" if origin else "") + ". A text version follows the graph.")
    return (_TEMPLATE.replace("__GRAPH__", data).replace("__ARIA__", html.escape(aria, quote=True))
            .replace("height:100%;border:1px", f"height:{height}px;border:1px"))


def _text_version(graph: dict[str, Any]) -> str:
    caption = {n["id"]: n["caption"] for n in graph.get("nodes", [])}
    status = {n["id"]: n.get("props", {}).get("status") for n in graph.get("nodes", [])}
    rows = []
    order = {"PROPAGATES_TO": 0, "CALLS": 1, "RAISED": 2, "LOGGED_IN": 3, "DEPLOYED_TO": 4, "FIRST_SEEN_AFTER": 5}
    for e in sorted(graph.get("edges", []), key=lambda e: order.get(e["type"], 9)):
        props = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in e.get("props", {}).items())
        if e["type"] == "PROPAGATES_TO":
            props = f"{e['style']}" + (f", {props}" if props else "")
        s, t = e["source"], e["target"]
        rows.append(f"<tr><td>{html.escape(caption.get(s, s))}"
                    f"{' <i>(' + status[s].replace('_', ' ') + ')</i>' if status.get(s) else ''}</td>"
                    f"<td><code>{html.escape(e['type'])}</code></td><td>{html.escape(caption.get(t, t))}"
                    f"{' <i>(' + status[t].replace('_', ' ') + ')</i>' if status.get(t) else ''}</td>"
                    f"<td>{html.escape(props)}</td></tr>")
    return ('<table style="width:100%;border-collapse:collapse;font-size:12.5px"><thead><tr style="text-align:left">'
            '<th>From</th><th>Relationship</th><th>To</th><th>Properties</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table>")


def render_incident_graph(graph: dict[str, Any] | None, height: int = 580, key: str = "graph") -> bool:
    """Draw the graph, then a text version and the Cypher export. Returns False when there is nothing to draw."""
    if not graph or len(graph.get("nodes") or []) < 2:
        return False
    components.html(graph_html(graph, height), height=height + 4, scrolling=False)
    with st.expander("Graph as a table, and Cypher to load it into Neo4j"):
        st.html(_text_version(graph))
        cypher = to_cypher(graph)
        st.download_button("Download Cypher (.cypher)", cypher, file_name=f"{key}.cypher", mime="text/plain",
                           key=f"{key}-cypher")
        st.code(cypher, language="cypher")
    return True
