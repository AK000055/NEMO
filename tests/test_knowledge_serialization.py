"""
tests/test_knowledge_serialization.py
=======================================
Tests that all data structures are JSON-serialisable and contain no secrets.
"""
import json
import time
import pytest
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.graph    import KnowledgeGraph, KnowledgeNode, RelationshipType
from core.knowledge.package  import (
    KnowledgeState, KnowledgeProvenance, EvidenceItem,
    ConfidenceSnapshot, KnowledgeClaim, KnowledgeQuality,
    KnowledgePackage, KnowledgeAcquisitionReport,
)
from core.knowledge.request  import KnowledgeRequest
from core.knowledge.metrics  import KnowledgeMetrics


# ── Shared helpers ────────────────────────────────────────────────────────────

def _provenance():
    return KnowledgeProvenance(
        origin_source         = KnowledgeSource.MEMORY,
        derived_from          = ("ev1",),
        acquisition_timestamp = time.time(),
        normalization_version = "1.0",
        evaluation_version    = "1.0",
        confidence_reason     = "no secrets here",
    )


def _evidence(state=KnowledgeState.SYNTHESIZED):
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = KnowledgeSource.MEMORY,
        title           = "Test title",
        content         = "Test content without secrets.",
        citation        = "ref1",
        timestamp       = time.time(),
        confidence      = 0.8,
        authority_score = 0.7,
        recency_score   = 0.6,
        state           = state,
        metadata        = {"category": "preferences"},
    )


def _claim():
    return KnowledgeClaim(
        claim          = "Test claim text.",
        supporting_ids = ("ev1",),
        confidence     = 0.8,
        source         = KnowledgeSource.MEMORY,
        provenance     = _provenance(),
    )


def _quality():
    return KnowledgeQuality(
        score=0.6, coverage_ratio=0.75,
        source_count=2, evidence_count=5,
        claim_count=2, conflict_count=0,
        missing_count=0, reason="test",
    )


def _package():
    return KnowledgePackage(
        package_id            = KnowledgePackage.make_id(),
        summary               = "Test summary.",
        claims                = (_claim(),),
        supporting_evidence   = (_evidence(),),
        conflicts             = (),
        confidence            = 0.75,
        confidence_history    = (ConfidenceSnapshot("synthesis", 0.75, "ok"),),
        knowledge_quality     = _quality(),
        citations             = ("ref1",),
        missing_information   = (),
        recommended_next_step = "proceed",
        analysis_time_ms      = 10.0,
        source_breakdown      = {"memory": 3},
        graph_snapshot        = {"graph_version": "1.0", "node_count": 2},
        reflection_notes      = (),
        metadata              = {},
    )


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestKnowledgeRequestSerialization:
    def test_json_serializable(self):
        r = KnowledgeRequest(
            request_id="abc", goal="test",
            sub_questions=("q1",), required_sources=(KnowledgeSource.MEMORY,),
            optional_sources=(), max_sources=5,
            requires_recency=True, requires_multiple_sources=False,
            requires_citations=False, requires_conflict_detection=True,
            requires_validation=True,
        )
        json.dumps(r.to_dict())

    def test_no_provider_references(self):
        r = KnowledgeRequest(
            request_id="abc", goal="test",
            sub_questions=(), required_sources=(),
            optional_sources=(), max_sources=5,
            requires_recency=False, requires_multiple_sources=False,
            requires_citations=False, requires_conflict_detection=False,
            requires_validation=False,
        )
        text = json.dumps(r.to_dict())
        for bad in ("gemini", "ollama", "openai", "claude", "anthropic", "nvidia"):
            assert bad not in text.lower()


class TestEvidenceItemSerialization:
    def test_json_serializable(self):
        json.dumps(_evidence().to_dict())

    def test_no_secrets_in_dict(self):
        ev = EvidenceItem(
            id=EvidenceItem.make_id(), source=KnowledgeSource.MEMORY,
            title="T", content="C", citation="",
            timestamp=time.time(), confidence=0.7,
            authority_score=0.6, recency_score=0.5,
            state=KnowledgeState.RAW,
            metadata={"password": "hidden", "category": "pref"},
        )
        # to_dict() does not include metadata
        d = ev.to_dict()
        assert "password" not in str(d)


class TestKnowledgeClaimSerialization:
    def test_json_serializable(self):
        json.dumps(_claim().to_dict())

    def test_provenance_in_dict(self):
        c = _claim()
        d = c.to_dict()
        assert "provenance" in d
        json.dumps(d["provenance"])


class TestKnowledgeQualitySerialization:
    def test_json_serializable(self):
        json.dumps(_quality().to_dict())

    def test_coverage_ratio_present(self):
        d = _quality().to_dict()
        assert "coverage_ratio" in d


class TestKnowledgePackageSerialization:
    def test_json_serializable(self):
        json.dumps(_package().to_dict())

    def test_confidence_history_present(self):
        d = _package().to_dict()
        assert "confidence_history" in d
        assert isinstance(d["confidence_history"], list)

    def test_reflection_notes_present_and_empty(self):
        d = _package().to_dict()
        assert "reflection_notes" in d
        assert d["reflection_notes"] == []

    def test_no_secrets_in_dict(self):
        pkg = KnowledgePackage(
            package_id=KnowledgePackage.make_id(),
            summary="summary",
            claims=(), supporting_evidence=(), conflicts=(),
            confidence=0.5,
            confidence_history=(ConfidenceSnapshot("synthesis", 0.5, "ok"),),
            knowledge_quality=_quality(),
            citations=(), missing_information=(),
            recommended_next_step="proceed",
            analysis_time_ms=5.0,
            source_breakdown={},
            graph_snapshot={},
            reflection_notes=(),
            metadata={"api_key": "leaked", "token": "leaked"},
        )
        text = json.dumps(pkg.to_dict())
        assert "leaked" not in text


class TestKnowledgeGraphSerialization:
    def test_snapshot_json_serializable(self):
        g = KnowledgeGraph()
        n = KnowledgeNode(id=KnowledgeNode.make_id(), type="evidence",
                          content="test", confidence=0.8)
        g.add_node(n)
        json.dumps(g.snapshot())


class TestKnowledgeAcquisitionReportSerialization:
    def test_json_serializable(self):
        r = KnowledgeAcquisitionReport(
            requested_sources=[KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT],
            successful_sources=[KnowledgeSource.MEMORY],
            unsupported_sources=[],
            failed_sources=[KnowledgeSource.CONTEXT],
            total_time_ms=7.3,
            evidence_generated=5,
        )
        json.dumps(r.to_dict())
