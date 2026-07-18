"""
core/knowledge/synthesis.py
============================
KnowledgeSynthesizer — builds KnowledgePackage from processed evidence.

Pipeline position: Conflict Detection → **Synthesize**

Steps:
    1. Deduplicate evidence (keep highest-confidence item per duplicate pair)
    2. Build KnowledgeGraph (claim nodes, evidence nodes, typed edges)
    3. Extract KnowledgeClaims with KnowledgeProvenance
    4. Compute KnowledgeQuality with coverage_ratio
    5. Build confidence_history from all ConfidenceSnapshots
    6. Assemble KnowledgePackage (immutable)

Design rules
------------
* No reasoning, no LLM, no planning, no execution.
* Pure deterministic organisation.
* Claims transition evidence items to state=SYNTHESIZED.
* graph_snapshot included in every KnowledgePackage.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

from core.knowledge.defaults import (
    DEFAULT_MAX_CLAIMS,
    DEFAULT_MIN_CONFIDENCE,
    KnowledgeSource,
    NORMALIZATION_VERSION,
    EVALUATION_VERSION,
)
from core.knowledge.graph import KnowledgeGraph, KnowledgeNode, RelationshipType
from core.knowledge.package import (
    ConfidenceSnapshot,
    EvidenceItem,
    KnowledgeClaim,
    KnowledgePackage,
    KnowledgeProvenance,
    KnowledgeQuality,
    KnowledgeState,
)

__all__ = ["KnowledgeSynthesizer"]

_log = logging.getLogger("orbit.knowledge.synthesis")


class KnowledgeSynthesizer:
    """
    Converts processed evidence into a KnowledgePackage.

    Parameters
    ----------
    max_claims : int
        Maximum number of KnowledgeClaims to include (default 10).
    min_confidence : float
        Evidence items below this threshold are excluded from synthesis.
    graph_enabled : bool
        When True, constructs a full KnowledgeGraph. When False, graph_snapshot
        is an empty dict (saves overhead for trivial queries).
    """

    def __init__(
        self,
        max_claims:    int   = DEFAULT_MAX_CLAIMS,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        graph_enabled:  bool  = True,
    ) -> None:
        self._max_claims     = max_claims
        self._min_confidence = min_confidence
        self._graph_enabled  = graph_enabled

    def synthesize(
        self,
        items:              List[EvidenceItem],
        conflicts:          List[Dict[str, Any]],
        confidence_history: List[ConfidenceSnapshot],
        goal:               str = "",
        required_sources:   Tuple[KnowledgeSource, ...] = (),
        t_start:            float = 0.0,
    ) -> KnowledgePackage:
        """
        Produce a KnowledgePackage from conflict-annotated evidence.

        Parameters
        ----------
        items : List[EvidenceItem]
            Items with state=CONFLICT_ANALYZED.
        conflicts : List[dict]
            Conflict descriptors from ConflictDetector.
        confidence_history : List[ConfidenceSnapshot]
            Snapshots from acquisition, evaluation, and conflict stages.
        goal : str
            Original user goal text.
        required_sources : tuple
            Required source set (for coverage_ratio calculation).
        t_start : float
            Unix timestamp when acquisition began (for timing).

        Returns
        -------
        KnowledgePackage
        """
        now = time.time()
        elapsed_ms = (now - t_start) * 1000 if t_start > 0 else 0.0

        # 1. Deduplicate — remove lower-confidence duplicate pairs
        dup_ids     = self._get_duplicate_ids(conflicts)
        good_items  = self._deduplicate(items, dup_ids)

        # 2. Filter by minimum confidence
        good_items = [i for i in good_items if i.confidence >= self._min_confidence]

        # 3. Build KnowledgeGraph
        graph = KnowledgeGraph()
        if self._graph_enabled:
            self._build_graph(graph, good_items, conflicts)

        # 4. Extract claims
        claims = self._extract_claims(good_items, conflicts, now)

        # 5. Compute quality metrics
        quality = self._compute_quality(
            all_items        = items,
            good_items       = good_items,
            claims           = claims,
            conflicts        = conflicts,
            required_sources = required_sources,
        )

        # 6. Final confidence snapshot (synthesis stage)
        synth_conf = (
            sum(c.confidence for c in claims) / len(claims) if claims
            else (sum(i.confidence for i in good_items) / len(good_items) if good_items else 0.0)
        )
        synth_conf = max(0.0, min(1.0, synth_conf))
        confidence_history = list(confidence_history) + [
            ConfidenceSnapshot(
                stage  = "synthesis",
                value  = round(synth_conf, 4),
                reason = (
                    f"{len(claims)} claim(s) extracted from "
                    f"{len(good_items)} evidence item(s)"
                ),
            )
        ]

        # 7. Citations and missing info
        citations = tuple(
            item.citation for item in good_items
            if item.citation
        )
        missing = tuple(
            c["reason"] for c in conflicts
            if c.get("type") == "missing"
        )

        # 8. Source breakdown
        source_breakdown: Dict[str, int] = {}
        for item in good_items:
            key = item.source.value
            source_breakdown[key] = source_breakdown.get(key, 0) + 1

        # 9. Recommended next step
        recommended = self._recommend_next(quality, conflicts, claims)

        # 10. Summary
        summary = self._build_summary(goal, claims, quality)

        # 11. Mark all included items as SYNTHESIZED
        synthesized_items = tuple(
            self._mark_synthesized(i) for i in good_items
        )

        return KnowledgePackage(
            package_id            = KnowledgePackage.make_id(),
            summary               = summary,
            claims                = tuple(claims[:self._max_claims]),
            supporting_evidence   = synthesized_items,
            conflicts             = tuple(conflicts),
            confidence            = synth_conf,
            confidence_history    = tuple(confidence_history),
            knowledge_quality     = quality,
            citations             = citations,
            missing_information   = missing,
            recommended_next_step = recommended,
            analysis_time_ms      = round(elapsed_ms, 3),
            source_breakdown      = source_breakdown,
            graph_snapshot        = graph.snapshot() if self._graph_enabled else {},
            reflection_notes      = (),
            metadata              = {},
        )

    # ── Graph construction ────────────────────────────────────────────────────

    def _build_graph(
        self,
        graph:     KnowledgeGraph,
        items:     List[EvidenceItem],
        conflicts: List[Dict[str, Any]],
    ) -> None:
        """Populate graph with evidence nodes and conflict edges."""
        conflict_pairs: Set[Tuple[str, str]] = set()
        for c in conflicts:
            if c.get("type") == "contradiction" and len(c.get("items", [])) == 2:
                a, b = c["items"][0], c["items"][1]
                conflict_pairs.add((a, b))
                conflict_pairs.add((b, a))

        for item in items:
            node = KnowledgeNode(
                id         = item.id,
                type       = "evidence",
                content    = item.content[:200],
                confidence = item.confidence,
                metadata   = {"source": item.source.value},
            )
            graph.add_node(node)

        # Add contradiction edges between conflicting pairs
        for (a_id, b_id) in conflict_pairs:
            if (b_id, a_id) not in {(e["from"], e["to"]) for e in graph.edges()}:
                graph.add_edge(a_id, RelationshipType.CONTRADICTS, b_id)

        # Add DERIVED_FROM edges for memory items
        for item in items:
            if item.source == KnowledgeSource.MEMORY:
                src_node_id = f"mem_src_{item.id}"
                src_node = KnowledgeNode(
                    id         = src_node_id,
                    type       = "source",
                    content    = "MemoryEngine",
                    confidence = 1.0,
                    metadata   = {},
                )
                graph.add_node(src_node)
                graph.add_edge(item.id, RelationshipType.DERIVED_FROM, src_node_id)

    def _add_claim_nodes(
        self,
        graph:  KnowledgeGraph,
        claims: List[KnowledgeClaim],
    ) -> None:
        """Add claim nodes and SUPPORTED_BY edges to the graph."""
        for claim in claims:
            claim_id = f"claim_{claim.claim[:20].replace(' ', '_')}"
            node = KnowledgeNode(
                id         = claim_id,
                type       = "claim",
                content    = claim.claim,
                confidence = claim.confidence,
                metadata   = {"source": claim.source.value},
            )
            graph.add_node(node)
            for ev_id in claim.supporting_ids:
                graph.add_edge(claim_id, RelationshipType.SUPPORTED_BY, ev_id)

    # ── Claim extraction ──────────────────────────────────────────────────────

    def _extract_claims(
        self,
        items:     List[EvidenceItem],
        conflicts: List[Dict[str, Any]],
        timestamp: float,
    ) -> List[KnowledgeClaim]:
        """
        Derive KnowledgeClaims from high-confidence evidence groups.

        Each item becomes a candidate claim. Items are grouped by source;
        the highest-confidence item per source becomes the primary claim.
        """
        if not items:
            return []

        # Group by source, keep highest-confidence per source
        by_source: Dict[KnowledgeSource, List[EvidenceItem]] = {}
        for item in items:
            by_source.setdefault(item.source, []).append(item)

        contradiction_ids: Set[str] = set()
        for c in conflicts:
            if c.get("type") == "contradiction":
                for cid in c.get("items", []):
                    contradiction_ids.add(cid)

        claims: List[KnowledgeClaim] = []
        for source, group in by_source.items():
            # Sort by confidence descending
            group.sort(key=lambda i: i.confidence, reverse=True)
            top = group[0]

            # Build a claim from the top item's content (first sentence)
            claim_text = _first_sentence(top.content)
            if not claim_text:
                continue

            # Confidence: average of group, minus penalty if in contradictions
            avg_conf = sum(i.confidence for i in group) / len(group)
            if top.id in contradiction_ids:
                avg_conf *= 0.80  # penalize contradicted evidence

            provenance = KnowledgeProvenance(
                origin_source         = source,
                derived_from          = tuple(i.id for i in group),
                acquisition_timestamp = timestamp,
                normalization_version = NORMALIZATION_VERSION,
                evaluation_version    = EVALUATION_VERSION,
                confidence_reason     = (
                    f"Average of {len(group)} {source.value} item(s); "
                    f"top confidence={top.confidence:.2f}"
                ),
            )

            claims.append(KnowledgeClaim(
                claim          = claim_text,
                supporting_ids = tuple(i.id for i in group),
                confidence     = round(max(0.0, min(1.0, avg_conf)), 4),
                source         = source,
                provenance     = provenance,
            ))

        # Sort claims by confidence descending
        claims.sort(key=lambda c: c.confidence, reverse=True)
        return claims[:self._max_claims]

    # ── Quality ───────────────────────────────────────────────────────────────

    def _compute_quality(
        self,
        all_items:        List[EvidenceItem],
        good_items:       List[EvidenceItem],
        claims:           List[KnowledgeClaim],
        conflicts:        List[Dict[str, Any]],
        required_sources: Tuple[KnowledgeSource, ...],
    ) -> KnowledgeQuality:
        """Compute KnowledgeQuality including coverage_ratio."""
        present_sources = {i.source for i in good_items}
        missing_count   = sum(
            1 for c in conflicts if c.get("type") == "missing"
        )
        conflict_count  = len(conflicts)

        # Coverage ratio (Improvement 5)
        if required_sources:
            required_set   = set(required_sources)
            available_req  = required_set & present_sources
            coverage_ratio = len(available_req) / max(len(required_set), 1)
        else:
            # No explicit requirements → coverage = source diversity score
            all_supported = {KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT}
            available = present_sources & all_supported
            coverage_ratio = len(available) / max(len(all_supported), 1)

        # Overall quality score
        source_score    = min(len(present_sources) / 2.0, 1.0)  # 2+ sources = full score
        evidence_score  = min(len(good_items) / 5.0, 1.0)       # 5+ items = full score
        claim_score     = min(len(claims) / 3.0, 1.0)            # 3+ claims = full score
        conflict_penalty = min(conflict_count * 0.05, 0.30)

        raw_score = (
            source_score   * 0.35 +
            evidence_score * 0.35 +
            claim_score    * 0.30
        ) - conflict_penalty
        score = max(0.0, min(1.0, raw_score))

        reason = (
            f"{len(present_sources)} source(s), "
            f"{len(good_items)} evidence item(s), "
            f"{len(claims)} claim(s), "
            f"{conflict_count} conflict(s); "
            f"coverage={coverage_ratio:.0%}"
        )

        return KnowledgeQuality(
            score          = round(score, 4),
            coverage_ratio = round(coverage_ratio, 4),
            source_count   = len(present_sources),
            evidence_count = len(all_items),
            claim_count    = len(claims),
            conflict_count = conflict_count,
            missing_count  = missing_count,
            reason         = reason,
        )

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get_duplicate_ids(self, conflicts: List[Dict[str, Any]]) -> Set[str]:
        """Return set of lower-confidence duplicate IDs to remove."""
        to_remove: Set[str] = set()
        for c in conflicts:
            if c.get("type") == "duplicate" and len(c.get("items", [])) == 2:
                to_remove.add(c["items"][1])  # keep first (higher confidence — sorted)
        return to_remove

    def _deduplicate(
        self,
        items:   List[EvidenceItem],
        dup_ids: Set[str],
    ) -> List[EvidenceItem]:
        return [i for i in items if i.id not in dup_ids]

    def _recommend_next(
        self,
        quality:   KnowledgeQuality,
        conflicts: List[Dict[str, Any]],
        claims:    List[KnowledgeClaim],
    ) -> str:
        if not claims:
            return "Acquire more evidence — no claims could be extracted."
        if quality.missing_count > 0:
            return "Acquire evidence from missing required sources."
        conflict_types = [c.get("type") for c in conflicts]
        if "contradiction" in conflict_types:
            return "Resolve contradictions before proceeding to execution."
        if quality.score < 0.30:
            return "Knowledge quality is low — consider Phase 10B web acquisition."
        if quality.coverage_ratio < 0.50:
            return "Incomplete source coverage — consider additional sources."
        return "Sufficient knowledge gathered — proceed to Decision Router."

    def _build_summary(
        self,
        goal:    str,
        claims:  List[KnowledgeClaim],
        quality: KnowledgeQuality,
    ) -> str:
        if not claims:
            return f"No knowledge gathered for: {goal[:60]}"
        top_claim = claims[0].claim if claims else ""
        return (
            f"Knowledge for '{goal[:50]}': "
            f"{len(claims)} claim(s) from {quality.source_count} source(s); "
            f"quality={quality.score:.0%}, confidence={claims[0].confidence:.0%}. "
            f"Top: {top_claim[:80]}"
        )

    @staticmethod
    def _mark_synthesized(item: EvidenceItem) -> EvidenceItem:
        return EvidenceItem(
            id              = item.id,
            source          = item.source,
            title           = item.title,
            content         = item.content,
            citation        = item.citation,
            timestamp       = item.timestamp,
            confidence      = item.confidence,
            authority_score = item.authority_score,
            recency_score   = item.recency_score,
            state           = KnowledgeState.SYNTHESIZED,
            metadata        = dict(item.metadata),
        )


def _first_sentence(text: str) -> str:
    """Extract the first sentence (up to 150 chars)."""
    if not text:
        return ""
    for sep in (".", "!", "?", "\n"):
        idx = text.find(sep)
        if 10 <= idx <= 150:
            return text[:idx + 1].strip()
    return text[:150].strip()
