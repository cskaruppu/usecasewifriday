"""The incident as a property graph, in the Neo4j style: labelled nodes, typed relationships, properties.

Nodes: Service, ErrorTemplate, Platform, Deployment, KBArticle, Incident.
Relationships:
  (Service)-[:CALLS]->(Service)                     from the CMDB / application catalogue
  (Service)-[:PROPAGATES_TO]->(Service)             failure travelled from a callee to its caller
                                                    (proven by shared trace ids, or probable by timing)
  (Service)-[:RAISED]->(ErrorTemplate)
  (ErrorTemplate)-[:LOGGED_IN]->(Platform)
  (Deployment)-[:DEPLOYED_TO]->(Service)
  (ErrorTemplate)-[:FIRST_SEEN_AFTER]->(Deployment)
  (ErrorTemplate)-[:MATCHES]->(KBArticle)
  (Deployment)-[:ROLLBACK_WITH]->(KBArticle)         the rollback runbook, when a change step cites it
  (ErrorTemplate)-[:SIMILAR_TO]->(Incident)
  (Incident)-[:RESOLVED_WITH]->(KBArticle)

The UI draws it; ``to_cypher`` turns it into statements that load it into a real Neo4j.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from error_log_analyzer.agent.evidence import EvidencePack, readable_template
from error_log_analyzer.store import from_epoch

if TYPE_CHECKING:  # pragma: no cover
    from error_log_analyzer.engine import Engine

LABELS = ["Service", "ErrorTemplate", "Platform", "Deployment", "KBArticle", "Incident"]
PLATFORM_NAMES = {"file": "Files", "splunk": "Splunk", "elasticsearch": "Elasticsearch", "opensearch": "OpenSearch",
                  "loki": "Loki", "servicenow": "ServiceNow", "http": "HTTP API", "mcp": "MCP", "upload": "Upload"}
MAX_HEALTHY_NEIGHBOURS = 6


class _Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []

    def node(self, nid: str, kind: str, caption: str, **props: Any) -> str:
        if nid not in self.nodes:
            self.nodes[nid] = {"id": nid, "label": kind, "caption": caption,
                               "props": {k: v for k, v in props.items() if v not in (None, "", [], {})}}
        else:
            self.nodes[nid]["props"].update({k: v for k, v in props.items() if v not in (None, "", [], {})})
        return nid

    def edge(self, src: str, dst: str, rel: str, style: str = "normal", **props: Any) -> None:
        if src not in self.nodes or dst not in self.nodes or src == dst:
            return
        if any(e["source"] == src and e["target"] == dst and e["type"] == rel for e in self.edges):
            return
        props = {k.rstrip("_"): v for k, v in props.items() if v not in (None, "")}
        self.edges.append({"id": f"e{len(self.edges)}", "source": src, "target": dst, "type": rel,
                           "style": style, "props": props})


def _svc(name: str) -> str:
    return f"svc:{name}"


def build_incident_graph(engine: "Engine", pack: EvidencePack, severity: str,
                         guide_steps_sources: set[str] | None = None) -> dict[str, Any]:
    g = _Graph()
    c = pack.cluster
    service = c["service"]
    corr = pack.correlation
    impact = pack.impact or {}
    calls = engine.call_map()

    # -- services: failing, at risk, and direct CMDB neighbours with no errors seen (context) ---------------
    def add_service(name: str, status: str, **extra: Any) -> str:
        meta = engine.apps.get(name)
        return g.node(_svc(name), "Service", name, name=name, status=status,
                      display_name=meta.display_name if meta else None,
                      tier=meta.criticality if meta else None, owner_team=meta.owner_team if meta else None,
                      in_cmdb=meta is not None, **extra)

    hop_by_service = {h["service"]: h for h in corr.hops}
    own_status = "origin" if corr.origin in (None, service) and corr.hops else "affected"
    if not corr.hops:
        own_status = "failing"
    add_service(service, own_status, focus=True)
    for h in corr.hops:
        status = "origin" if h["service"] == corr.origin else "affected"
        add_service(h["service"], status, errors=h.get("errors"), first_error=h.get("first_error"),
                    relation=h.get("relation"))
    for r in impact.get("at_risk_services", []):
        add_service(r["service"], "at_risk", why=r.get("why"), distance=r.get("distance"))
    healthy = 0
    for centre in dict.fromkeys([corr.origin or service, service]):
        neighbours = sorted(calls.get(centre, set()) | {a for a, cs in calls.items() if centre in cs})
        for n in neighbours:
            if _svc(n) not in g.nodes and healthy < MAX_HEALTHY_NEIGHBOURS:
                add_service(n, "no_errors")
                healthy += 1
    names = [n["props"]["name"] for n in g.nodes.values()]
    for a in names:
        for b in names:
            if b in calls.get(a, set()):
                g.edge(_svc(a), _svc(b), "CALLS", source_="CMDB")

    # -- how the failure travelled: from the origin, callee to caller ---------------------------------------
    failing = [h["service"] for h in corr.hops]
    for h in corr.hops:
        name = h["service"]
        if name == corr.origin:
            continue
        callees = [f for f in failing if f != name and f in calls.get(name, set())]
        frm = callees[0] if callees else corr.origin
        if frm:
            proven = h.get("link") == "trace"
            g.edge(_svc(frm), _svc(name), "PROPAGATES_TO", "proven" if proven else "probable",
                   evidence="shared trace ids" if proven else "dependency map + timing",
                   shared_traces=corr.traces if proven else None, first_error=h.get("first_error"))

    # -- error templates and the platforms that logged them ---------------------------------------------------
    sd = pack.severity_detail or {}
    focus = g.node(f"tpl:{c['cluster_id']}", "ErrorTemplate", c["cluster_id"], focus=True,
                   template=readable_template(c["template"])[:160], level=c["level"], severity=severity,
                   severity_label=sd.get("label"), events=c.get("count"), category=pack.prediction.category,
                   first_seen=c.get("first_seen_str"), rate_per_min=impact.get("rate_per_min"),
                   trend=impact.get("trend"))
    g.edge(_svc(service), focus, "RAISED", events=c.get("count"))
    for platform, levels in (sd.get("by_platform") or {}).items():
        pid = g.node(f"platform:{platform}", "Platform", PLATFORM_NAMES.get(platform, platform), type=platform)
        g.edge(focus, pid, "LOGGED_IN", events=sum(levels.values()),
               levels=", ".join(f"{k} {v}" for k, v in levels.items()))
    for h in corr.hops:
        tid = h.get("top_cluster")
        if tid and tid != c["cluster_id"]:
            row = engine.store.one("SELECT cluster_id, template, level, count, severity, category FROM clusters "
                                   "WHERE cluster_id = ?", (tid,))
            if row:
                nid = g.node(f"tpl:{tid}", "ErrorTemplate", tid, template=readable_template(row["template"])[:160],
                             level=row["level"], severity=row["severity"], events=row["count"],
                             category=row["category"])
                g.edge(_svc(h["service"]), nid, "RAISED", events=row["count"])
                if h.get("source_type"):
                    pid = g.node(f"platform:{h['source_type']}", "Platform",
                                 PLATFORM_NAMES.get(h["source_type"], h["source_type"]), type=h["source_type"])
                    g.edge(nid, pid, "LOGGED_IN", events=h.get("errors"))

    # -- the release ----------------------------------------------------------------------------------------
    d = pack.deployment
    if d and pack.new_since_deploy:
        did = g.node(pack.deploy_id or f"deploy:{d.service}@{d.version}", "Deployment", d.version,
                     service=d.service, version=d.version, previous_version=d.previous_version,
                     deployed_at=f"{d.time:%Y-%m-%d %H:%M:%S} UTC", env=d.env)
        g.edge(did, _svc(d.service), "DEPLOYED_TO")
        minutes = round((c["first_seen"] - d.time.timestamp()) / 60, 1)
        g.edge(focus, did, "FIRST_SEEN_AFTER", minutes_after=minutes)

    # -- knowledge: runbooks, past incidents ---------------------------------------------------------------
    for h in pack.kb_hits:
        if h.relevance >= 0.5:
            a = h.doc.obj
            kid = g.node(a.id, "KBArticle", a.id, title=a.title, category=a.category,
                         source=getattr(a, "source", None), url=getattr(a, "url", None))
            g.edge(focus, kid, "MATCHES", relevance=round(h.relevance, 2), signature_match=bool(h.signature))
    rb = pack.rollback_runbook
    if rb and d and pack.new_since_deploy and (guide_steps_sources is None or rb.id in guide_steps_sources):
        g.node(rb.id, "KBArticle", rb.id, title=rb.title, category=rb.category)
        g.edge(pack.deploy_id or "", rb.id, "ROLLBACK_WITH")
    for h in pack.incident_hits[:3]:
        if h.relevance >= 0.5:
            i = h.doc.obj
            iid = g.node(i.id, "Incident", i.id, title=i.title, service=i.service, category=i.category,
                         opened_at=i.opened_at.isoformat() if i.opened_at else None,
                         minutes_to_resolve=round(i.minutes_to_resolve) if i.minutes_to_resolve else None,
                         resolution=i.resolution[:240], url=i.url)
            g.edge(focus, iid, "SIMILAR_TO", relevance=round(h.relevance, 2))
            for ref in i.kb_refs:
                g.edge(iid, ref, "RESOLVED_WITH")

    counts = {lbl: sum(1 for n in g.nodes.values() if n["label"] == lbl) for lbl in LABELS}
    return {"nodes": list(g.nodes.values()), "edges": g.edges, "labels": {k: v for k, v in counts.items() if v},
            "method": corr.method, "note": corr.note,
            "generated_at": from_epoch(c["last_seen"]).isoformat() if c.get("last_seen") else None}


# ---------------------------------------------------------------------------
# Cypher export
# ---------------------------------------------------------------------------

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _lit(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)) and all(isinstance(v, (str, int, float, bool)) for v in value):
        return "[" + ", ".join(_lit(v) for v in value) + "]"
    if not isinstance(value, str):
        value = json.dumps(value, default=str)
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


def _map(props: dict[str, Any]) -> str:
    items = [f"{k if _IDENT.match(k) else '`' + k.replace('`', '') + '`'}: {_lit(v)}" for k, v in props.items()
             if v is not None]
    return "{" + ", ".join(items) + "}"


def to_cypher(graph: dict[str, Any]) -> str:
    """Statements that load the graph into Neo4j (MERGE on id, so running them twice changes nothing)."""
    lines = ["// TCS AI-Driven Application Error Log Analyzer: incident graph. Paste into Neo4j Browser and run.",
             "// Values are masked as in the analyzer; ids are stable, so re-running updates in place."]
    for n in graph["nodes"]:
        label = n["label"] if _IDENT.match(n["label"]) else "Node"
        props = {"caption": n["caption"], **n["props"]}
        lines.append(f"MERGE (n:{label} {{id: {_lit(n['id'])}}}) SET n += {_map(props)};")
    for e in graph["edges"]:
        rel = e["type"] if _IDENT.match(e["type"]) else "RELATED_TO"
        props = {"style": e["style"], **e["props"]}
        lines.append(f"MATCH (a {{id: {_lit(e['source'])}}}), (b {{id: {_lit(e['target'])}}}) "
                     f"MERGE (a)-[r:{rel}]->(b) SET r += {_map(props)};")
    return "\n".join(lines) + "\n"
