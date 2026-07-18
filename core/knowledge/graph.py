"""
core/knowledge/graph.py
========================
KnowledgeGraph — ORBIT's lightweight internal knowledge representation.

This is NOT Neo4j. This is NOT RDF.
It is a simple in-memory directed graph of KnowledgeNodes and typed edges,
used internally by the synthesis pipeline.

KnowledgePackage exposes only a serialised snapshot via graph_snapshot.

Design rules
------------
* KnowledgeNode is immutable (frozen dataclass).
* KnowledgeGraph is mutable during construction, then snapshot()d.
* No provider references, no model names, no secrets.
* GRAPH_VERSION is a class-level constant incremented on schema changes. (Improvement 6)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, Optional, Tuple

__all__ = [
    "RelationshipType",
    "KnowledgeNode",
    "KnowledgeGraph",
]


# ══════════════════════════════════════════════════════════════════════════════
# RelationshipType
# ══════════════════════════════════════════════════════════════════════════════

class RelationshipType(str, Enum):
    """
    Typed edge labels for the KnowledgeGraph.

    Values
    ------
    SUPPORTS         — node A provides evidence supporting node B.
    CONTRADICTS      — node A contradicts node B.
    DERIVED_FROM     — node A was derived from node B.
    RELATED_TO       — nodes are semantically related (weak link).
    SUPPORTED_BY     — node A (claim) is supported by node B (evidence).
    CONTRADICTED_BY  — node A (claim) is contradicted by node B (evidence).
    """
    SUPPORTS        = "supports"
    CONTRADICTS     = "contradicts"
    DERIVED_FROM    = "derived_from"
    RELATED_TO      = "related_to"
    SUPPORTED_BY    = "supported_by"
    CONTRADICTED_BY = "contradicted_by"

    def label(self) -> str:
        return self.value.replace("_", " ").upper()

    def inverse(self) -> "RelationshipType":
        """Return the logical inverse relationship."""
        _inverses = {
            RelationshipType.SUPPORTS:        RelationshipType.SUPPORTED_BY,
            RelationshipType.SUPPORTED_BY:    RelationshipType.SUPPORTS,
            RelationshipType.CONTRADICTS:     RelationshipType.CONTRADICTED_BY,
            RelationshipType.CONTRADICTED_BY: RelationshipType.CONTRADICTS,
            RelationshipType.DERIVED_FROM:    RelationshipType.RELATED_TO,
            RelationshipType.RELATED_TO:      RelationshipType.RELATED_TO,
        }
        return _inverses.get(self, RelationshipType.RELATED_TO)


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeNode
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class KnowledgeNode:
    """
    An immutable node in the KnowledgeGraph.

    Attributes
    ----------
    id : str
        Unique identifier (12-char UUID fragment).
    type : str
        Node category: "claim" | "evidence" | "question" | "source".
    content : str
        The node's textual content.
    confidence : float
        Certainty score in [0.0, 1.0].
    metadata : dict
        Sanitized pass-through. No secrets.
    """
    id:         str
    type:       str       # "claim" | "evidence" | "question" | "source"
    content:    str
    confidence: float
    metadata:   Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id":         self.id,
            "type":       self.type,
            "content":    self.content[:200],
            "confidence": round(self.confidence, 4),
        }

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeGraph  (Improvement 6 — graph_version)
# ══════════════════════════════════════════════════════════════════════════════

class KnowledgeGraph:
    """
    Lightweight in-memory directed graph for the Knowledge Core.

    Nodes are KnowledgeNode instances.
    Edges are typed RelationshipType links between node IDs.

    Class Attributes
    ----------------
    GRAPH_VERSION : str
        Schema version stamp.  Increment whenever the node/edge format changes.
        Included in every snapshot() so persisted snapshots remain identifiable.

    Usage
    -----
    >>> g = KnowledgeGraph()
    >>> n = KnowledgeNode(id="abc", type="claim", content="...", confidence=0.8)
    >>> g.add_node(n)
    >>> g.add_edge("abc", RelationshipType.SUPPORTED_BY, "def")
    >>> snap = g.snapshot()
    """

    GRAPH_VERSION: ClassVar[str] = "1.0"   # Improvement 6

    def __init__(self) -> None:
        self._nodes: Dict[str, KnowledgeNode] = {}
        self._edges: List[Dict[str, str]]     = []

    # ── Mutation ─────────────────────────────────────────────────────────────

    def add_node(self, node: KnowledgeNode) -> None:
        """Add a node to the graph. Silently replaces if id already exists."""
        self._nodes[node.id] = node

    def add_edge(
        self,
        from_id: str,
        rel:     RelationshipType,
        to_id:   str,
    ) -> None:
        """
        Add a typed directed edge from_id → to_id.

        Both node IDs must exist (checked softly — unknown IDs are accepted
        to tolerate incremental construction; unknown nodes simply won't appear
        in get_related results).
        """
        self._edges.append({
            "from": from_id,
            "rel":  rel.value,
            "to":   to_id,
        })

    # ── Read ─────────────────────────────────────────────────────────────────

    def nodes(self) -> List[KnowledgeNode]:
        """Return all nodes in insertion order."""
        return list(self._nodes.values())

    def edges(self) -> List[Dict[str, str]]:
        """Return all edges as dicts {from, rel, to}."""
        return list(self._edges)

    def node_count(self) -> int:
        return len(self._nodes)

    def edge_count(self) -> int:
        return len(self._edges)

    def get_node(self, node_id: str) -> Optional[KnowledgeNode]:
        return self._nodes.get(node_id)

    def get_related(
        self,
        node_id: str,
        rel:     RelationshipType,
    ) -> List[KnowledgeNode]:
        """
        Return all nodes reachable from node_id via relationship rel.

        Traverses outgoing edges only.
        """
        result = []
        for edge in self._edges:
            if edge["from"] == node_id and edge["rel"] == rel.value:
                target = self._nodes.get(edge["to"])
                if target is not None:
                    result.append(target)
        return result

    def get_incoming(
        self,
        node_id: str,
        rel:     RelationshipType,
    ) -> List[KnowledgeNode]:
        """Return all nodes that have an outgoing edge of type rel into node_id."""
        result = []
        for edge in self._edges:
            if edge["to"] == node_id and edge["rel"] == rel.value:
                source = self._nodes.get(edge["from"])
                if source is not None:
                    result.append(source)
        return result

    # ── Snapshot ──────────────────────────────────────────────────────────────

    def snapshot(self) -> Dict[str, Any]:
        """
        Return a JSON-serialisable snapshot of the graph.

        Includes graph_version for schema identification.  (Improvement 6)
        """
        return {
            "graph_version": self.GRAPH_VERSION,
            "node_count":    self.node_count(),
            "edge_count":    self.edge_count(),
            "nodes":         [n.to_dict() for n in self._nodes.values()],
            "edges":         list(self._edges),
        }

    def __repr__(self) -> str:
        return (
            f"KnowledgeGraph(v={self.GRAPH_VERSION}, "
            f"nodes={self.node_count()}, edges={self.edge_count()})"
        )
