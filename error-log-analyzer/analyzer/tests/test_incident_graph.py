"""The incident graph (Neo4j style) and its Cypher export."""

from error_log_analyzer.engine import Engine
from error_log_analyzer.incident_graph import to_cypher
from error_log_analyzer.pipeline.parse import parse_lines

from tests.conftest import demo_lines
from tests.test_impact import _cluster, _untraced_lines


def _graph(settings, lines, service="payments-api", text="HikariPool", deps=False):
    e = Engine(settings)
    if deps:
        e.apps["payments-api"].upstream = ["order-service"]
        e.apps["order-service"].upstream = ["web-shop"]
    e.ingest(parse_lines(lines, source="test", source_type="file"), guide_delay=0)
    e.drain_queue()
    return e.cluster_detail(_cluster(e, service, text)["cluster_id"])["graph"]


def _rels(g):
    cap = {n["id"]: n["caption"] for n in g["nodes"]}
    return {(cap[e["source"]], e["type"], cap[e["target"]]): e for e in g["edges"]}


def test_graph_has_typed_nodes_and_the_proven_failure_path(settings):
    g = _graph(settings, demo_lines())
    labels = {n["label"] for n in g["nodes"]}
    assert {"Service", "ErrorTemplate", "Platform", "Deployment", "KBArticle", "Incident"} <= labels
    status = {n["caption"]: n["props"].get("status") for n in g["nodes"] if n["label"] == "Service"}
    assert status == {"payments-api": "origin", "order-service": "affected"}
    rels = _rels(g)
    path = rels[("payments-api", "PROPAGATES_TO", "order-service")]
    assert path["style"] == "proven" and path["props"]["shared_traces"] >= 20
    focus = next(n for n in g["nodes"] if n["label"] == "ErrorTemplate" and n["props"].get("focus"))
    assert ("payments-api", "RAISED", focus["caption"]) in rels
    assert (focus["caption"], "FIRST_SEEN_AFTER", "2.3.1") in rels
    assert ("2.3.1", "DEPLOYED_TO", "payments-api") in rels
    assert (focus["caption"], "MATCHES", "KB-9001") in rels
    assert (focus["caption"], "SIMILAR_TO", "INC-90001") in rels
    assert (focus["caption"], "LOGGED_IN", "Files") in rels
    assert all(e["source"] != e["target"] for e in g["edges"])


def test_graph_without_traces_is_probable_and_shows_who_is_at_risk(settings):
    g = _graph(settings, _untraced_lines(), deps=True)
    rels = _rels(g)
    assert rels[("payments-api", "PROPAGATES_TO", "order-service")]["style"] == "probable"
    assert ("order-service", "CALLS", "payments-api") in rels and ("web-shop", "CALLS", "order-service") in rels
    status = {n["caption"]: n["props"].get("status") for n in g["nodes"] if n["label"] == "Service"}
    assert status["web-shop"] == "at_risk" and g["method"] == "time+dependency"


def test_cypher_export_loads_every_node_and_relationship_idempotently(settings):
    g = _graph(settings, demo_lines())
    cy = to_cypher(g)
    merges = [ln for ln in cy.splitlines() if ln.startswith("MERGE (n:")]
    rels = [ln for ln in cy.splitlines() if ln.startswith("MATCH (a")]
    assert len(merges) == len(g["nodes"]) and len(rels) == len(g["edges"])
    assert "MERGE (n:Service {id: 'svc:payments-api'})" in cy
    assert any("MERGE (a)-[r:PROPAGATES_TO]->(b)" in ln and "style: 'proven'" in ln for ln in rels)
    assert "CREATE" not in cy and "DELETE" not in cy  # MERGE only: re-running changes nothing


def test_cypher_escapes_quotes_and_unsafe_names():
    g = {"nodes": [{"id": "a'1", "label": "Service", "caption": "it's", "props": {"bad key": "x\\'y", "n": 2}},
                   {"id": "b", "label": "Bad Label", "caption": "b", "props": {}}],
         "edges": [{"source": "a'1", "target": "b", "type": "NOT VALID", "style": "normal", "props": {}}]}
    cy = to_cypher(g)
    assert "{id: 'a\\'1'}" in cy and "caption: 'it\\'s'" in cy and "`bad key`: 'x\\\\\\'y'" in cy
    assert "(n:Node {id: 'b'})" in cy and "[r:RELATED_TO]" in cy


def test_graph_html_embeds_data_safely():
    from error_log_analyzer.ui.incident_graph import graph_html

    g = {"nodes": [{"id": "x", "label": "Service", "caption": "</script><script>alert(1)</script>", "props": {}},
                   {"id": "y", "label": "Service", "caption": "y", "props": {}}], "edges": []}
    page = graph_html(g)
    assert "</script><script>alert(1)" not in page and "<\\/script>" in page
