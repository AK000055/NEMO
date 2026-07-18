"""
tests/test_knowledge_metrics.py
================================
Tests for KnowledgeMetrics — counters, KnowledgeAcquisitionReport recording, reset, to_dict.
"""
import time
import pytest
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.metrics  import KnowledgeMetrics
from core.knowledge.package  import (
    KnowledgeAcquisitionReport, KnowledgePackage,
    KnowledgeClaim, KnowledgeQuality, KnowledgeState,
    KnowledgeProvenance, ConfidenceSnapshot, EvidenceItem,
)


def _empty_package(claims_n=2, evidence_n=3, conflicts_n=1, citations_n=1,
                   quality_score=0.5, confidence=0.7, time_ms=10.0):
    """Build a minimal KnowledgePackage for metrics testing."""
    quality = KnowledgeQuality(
        score=quality_score, coverage_ratio=0.75,
        source_count=1, evidence_count=evidence_n,
        claim_count=claims_n, conflict_count=conflicts_n,
        missing_count=0, reason="test",
    )
    prov = KnowledgeProvenance(
        origin_source=KnowledgeSource.MEMORY,
        derived_from=("ev1",),
        acquisition_timestamp=time.time(),
        normalization_version="1.0",
        evaluation_version="1.0",
        confidence_reason="test",
    )
    claims = tuple(
        KnowledgeClaim(
            claim=f"Claim {i}", supporting_ids=(f"ev{i}",),
            confidence=0.7, source=KnowledgeSource.MEMORY, provenance=prov,
        )
        for i in range(claims_n)
    )

    def _ev():
        return EvidenceItem(
            id=EvidenceItem.make_id(), source=KnowledgeSource.MEMORY,
            title="T", content="C", citation="ref" if citations_n else "",
            timestamp=time.time(), confidence=0.7, authority_score=0.6,
            recency_score=0.5, state=KnowledgeState.SYNTHESIZED, metadata={},
        )

    evidence = tuple(_ev() for _ in range(evidence_n))
    conflicts = tuple({"type": "duplicate", "items": ["a", "b"]} for _ in range(conflicts_n))
    citations = tuple(f"ref{i}" for i in range(citations_n))

    return KnowledgePackage(
        package_id=KnowledgePackage.make_id(),
        summary="summary",
        claims=claims,
        supporting_evidence=evidence,
        conflicts=conflicts,
        confidence=confidence,
        confidence_history=(ConfidenceSnapshot("synthesis", confidence, "ok"),),
        knowledge_quality=quality,
        citations=citations,
        missing_information=(),
        recommended_next_step="proceed",
        analysis_time_ms=time_ms,
        source_breakdown={"memory": evidence_n},
        graph_snapshot={"graph_version": "1.0", "node_count": 3, "edge_count": 2},
        reflection_notes=(),
        metadata={},
    )


def _report(requested=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
            successful=(KnowledgeSource.MEMORY,),
            unsupported=(), failed=(), time_ms=8.5, evidence=4):
    return KnowledgeAcquisitionReport(
        requested_sources   = list(requested),
        successful_sources  = list(successful),
        unsupported_sources = list(unsupported),
        failed_sources      = list(failed),
        total_time_ms       = time_ms,
        evidence_generated  = evidence,
    )


class TestKnowledgeMetricsCounters:
    def test_initial_state_all_zero(self):
        m = KnowledgeMetrics()
        assert m.knowledge_requests == 0
        assert m.knowledge_packages == 0
        assert m.total_claims == 0

    def test_record_increments_counters(self):
        m = KnowledgeMetrics()
        pkg = _empty_package(claims_n=2, evidence_n=3, conflicts_n=1, citations_n=1)
        m.record(pkg, _report())
        assert m.knowledge_requests == 1
        assert m.knowledge_packages == 1
        assert m.total_claims == 2
        assert m.total_evidence == 3
        assert m.total_conflicts == 1
        assert m.total_citations == 1

    def test_multiple_records_accumulate(self):
        m = KnowledgeMetrics()
        for _ in range(3):
            m.record(_empty_package(claims_n=2), _report())
        assert m.knowledge_packages == 3
        assert m.total_claims == 6

    def test_graph_counters_accumulate(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(), _report())
        assert m.graph_nodes == 3
        assert m.graph_edges == 2

    def test_source_usage_tracked(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(evidence_n=4), _report())
        assert m.source_usage.get("memory", 0) == 4

    def test_failed_request_increments_requests(self):
        m = KnowledgeMetrics()
        m.record_failed_request()
        assert m.knowledge_requests == 1
        assert m.knowledge_packages == 0


class TestKnowledgeMetricsAverages:
    def test_avg_quality_computed(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(quality_score=0.6), _report())
        m.record(_empty_package(quality_score=0.8), _report())
        assert abs(m.avg_quality - 0.7) < 0.01

    def test_avg_confidence_computed(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(confidence=0.5), _report(time_ms=5.0))
        m.record(_empty_package(confidence=0.9), _report(time_ms=15.0))
        assert abs(m.avg_confidence - 0.7) < 0.01

    def test_avg_acquisition_time(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(time_ms=10.0), _report())
        m.record(_empty_package(time_ms=20.0), _report())
        assert abs(m.avg_acquisition_time_ms - 15.0) < 0.1

    def test_avg_quality_zero_when_no_requests(self):
        m = KnowledgeMetrics()
        assert m.avg_quality == 0.0

    def test_avg_acq_time_zero_when_no_requests(self):
        m = KnowledgeMetrics()
        assert m.avg_acquisition_time_ms == 0.0


class TestKnowledgeMetricsReset:
    def test_reset_clears_all_counters(self):
        m = KnowledgeMetrics()
        for _ in range(3):
            m.record(_empty_package(), _report())
        m.reset()
        assert m.knowledge_requests == 0
        assert m.knowledge_packages == 0
        assert m.total_claims == 0
        assert m.source_usage == {}

    def test_reset_clears_internal_sums(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(quality_score=0.8), _report())
        m.reset()
        assert m.avg_quality == 0.0


class TestKnowledgeMetricsToDict:
    def test_to_dict_has_all_keys(self):
        m = KnowledgeMetrics()
        m.record(_empty_package(), _report())
        d = m.to_dict()
        for key in (
            "knowledge_requests", "knowledge_packages",
            "graph_nodes", "graph_edges",
            "total_claims", "total_evidence",
            "total_conflicts", "total_citations",
            "avg_quality", "avg_confidence",
            "avg_acquisition_time_ms", "source_usage",
        ):
            assert key in d, f"Missing key: {key}"

    def test_to_dict_json_serializable(self):
        import json
        m = KnowledgeMetrics()
        m.record(_empty_package(), _report())
        # Should not raise
        json.dumps(m.to_dict())
