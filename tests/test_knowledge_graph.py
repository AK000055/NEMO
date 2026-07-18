"""
tests/test_knowledge_graph.py
==============================
Tests for KnowledgeGraph, KnowledgeNode, RelationshipType, and GRAPH_VERSION.
"""
import pytest
from core.knowledge.graph import KnowledgeGraph, KnowledgeNode, RelationshipType


def _node(type_: str = "evidence", content: str = "test", conf: float = 0.8) -> KnowledgeNode:
    return KnowledgeNode(
        id         = KnowledgeNode.make_id(),
        type       = type_,
        content    = content,
        confidence = conf,
    )


class TestKnowledgeGraphVersion:
    def test_graph_version_is_string(self):
        assert isinstance(KnowledgeGraph.GRAPH_VERSION, str)

    def test_graph_version_in_snapshot(self):
        g = KnowledgeGraph()
        snap = g.snapshot()
        assert snap["graph_version"] == KnowledgeGraph.GRAPH_VERSION


class TestKnowledgeGraphNodes:
    def test_add_and_retrieve(self):
        g = KnowledgeGraph()
        n = _node()
        g.add_node(n)
        assert g.node_count() == 1
        assert g.get_node(n.id) is n

    def test_add_multiple_nodes(self):
        g = KnowledgeGraph()
        for _ in range(5):
            g.add_node(_node())
        assert g.node_count() == 5

    def test_replace_existing_node(self):
        g = KnowledgeGraph()
        n1 = _node(content="original")
        g.add_node(n1)
        n2 = KnowledgeNode(id=n1.id, type="claim", content="replaced", confidence=0.9)
        g.add_node(n2)
        assert g.node_count() == 1
        assert g.get_node(n1.id).content == "replaced"

    def test_nodes_returns_list(self):
        g = KnowledgeGraph()
        g.add_node(_node())
        assert isinstance(g.nodes(), list)


class TestKnowledgeGraphEdges:
    def test_add_edge(self):
        g = KnowledgeGraph()
        n1, n2 = _node(), _node()
        g.add_node(n1); g.add_node(n2)
        g.add_edge(n1.id, RelationshipType.SUPPORTS, n2.id)
        assert g.edge_count() == 1

    def test_get_related(self):
        g = KnowledgeGraph()
        n1, n2 = _node(), _node()
        g.add_node(n1); g.add_node(n2)
        g.add_edge(n1.id, RelationshipType.SUPPORTS, n2.id)
        related = g.get_related(n1.id, RelationshipType.SUPPORTS)
        assert len(related) == 1
        assert related[0].id == n2.id

    def test_get_related_wrong_type(self):
        g = KnowledgeGraph()
        n1, n2 = _node(), _node()
        g.add_node(n1); g.add_node(n2)
        g.add_edge(n1.id, RelationshipType.SUPPORTS, n2.id)
        related = g.get_related(n1.id, RelationshipType.CONTRADICTS)
        assert related == []

    def test_get_incoming(self):
        g = KnowledgeGraph()
        n1, n2 = _node(), _node()
        g.add_node(n1); g.add_node(n2)
        g.add_edge(n1.id, RelationshipType.SUPPORTS, n2.id)
        incoming = g.get_incoming(n2.id, RelationshipType.SUPPORTS)
        assert len(incoming) == 1
        assert incoming[0].id == n1.id


class TestKnowledgeGraphSnapshot:
    def test_snapshot_structure(self):
        g = KnowledgeGraph()
        g.add_node(_node())
        snap = g.snapshot()
        assert set(snap.keys()) >= {"graph_version", "node_count", "edge_count", "nodes", "edges"}

    def test_snapshot_counts_match(self):
        g = KnowledgeGraph()
        n1, n2 = _node(), _node()
        g.add_node(n1); g.add_node(n2)
        g.add_edge(n1.id, RelationshipType.DERIVED_FROM, n2.id)
        snap = g.snapshot()
        assert snap["node_count"] == 2
        assert snap["edge_count"] == 1


class TestRelationshipType:
    def test_all_types_have_inverse(self):
        for rt in RelationshipType:
            inv = rt.inverse()
            assert isinstance(inv, RelationshipType)

    def test_label_is_string(self):
        for rt in RelationshipType:
            assert isinstance(rt.label(), str)


class TestKnowledgeNodeFrozen:
    def test_frozen(self):
        n = _node()
        with pytest.raises((AttributeError, TypeError)):
            n.content = "changed"

    def test_to_dict(self):
        n = _node(type_="claim", content="test claim")
        d = n.to_dict()
        assert d["type"] == "claim"
        assert "confidence" in d
