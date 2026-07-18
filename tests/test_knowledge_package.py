"""
tests/test_knowledge_package.py
================================
Tests for package.py data structures:
  - KnowledgeState lifecycle
  - KnowledgeProvenance immutability and to_dict
  - EvidenceItem with state
  - ConfidenceSnapshot
  - KnowledgeClaim with provenance
  - KnowledgeQuality with coverage_ratio
  - KnowledgePackage with confidence_history and reflection_notes=()
"""
import time
import pytest
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.package  import (
    KnowledgeState,
    KnowledgeProvenance,
    EvidenceItem,
    ConfidenceSnapshot,
    KnowledgeClaim,
    KnowledgeQuality,
    KnowledgePackage,
    KnowledgeAcquisitionReport,
)


def _provenance(**kw):
    return KnowledgeProvenance(
        origin_source         = kw.get("source", KnowledgeSource.MEMORY),
        derived_from          = kw.get("derived_from", ("ev1",)),
        acquisition_timestamp = kw.get("ts", time.time()),
        normalization_version = "1.0",
        evaluation_version    = "1.0",
        confidence_reason     = "test reason",
    )


def _evidence(state=KnowledgeState.RAW, conf=0.8):
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = KnowledgeSource.MEMORY,
        title           = "Test Evidence",
        content         = "Some test content about a topic.",
        citation        = "",
        timestamp       = time.time(),
        confidence      = conf,
        authority_score = 0.7,
        recency_score   = 0.6,
        state           = state,
        metadata        = {},
    )


def _claim(**kw):
    return KnowledgeClaim(
        claim          = "Test claim statement.",
        supporting_ids = ("ev1", "ev2"),
        confidence     = 0.8,
        source         = KnowledgeSource.MEMORY,
        provenance     = _provenance(),
    )


def _quality(**kw):
    return KnowledgeQuality(
        score          = kw.get("score", 0.6),
        coverage_ratio = kw.get("coverage", 0.75),
        source_count   = 2,
        evidence_count = 5,
        claim_count    = 2,
        conflict_count = 0,
        missing_count  = 0,
        reason         = "test quality",
    )


# ── KnowledgeState ────────────────────────────────────────────────────────────

class TestKnowledgeState:
    def test_all_states_exist(self):
        states = [s.value for s in KnowledgeState]
        for expected in ("raw", "normalized", "evaluated", "conflict_analyzed", "synthesized"):
            assert expected in states

    def test_label_is_string(self):
        for s in KnowledgeState:
            assert isinstance(s.label(), str)


# ── KnowledgeProvenance ───────────────────────────────────────────────────────

class TestKnowledgeProvenance:
    def test_frozen(self):
        p = _provenance()
        with pytest.raises((AttributeError, TypeError)):
            p.normalization_version = "2.0"

    def test_derived_from_is_tuple(self):
        p = _provenance(derived_from=["ev1", "ev2"])
        assert isinstance(p.derived_from, tuple)

    def test_to_dict_keys(self):
        p = _provenance()
        d = p.to_dict()
        for key in ("origin_source", "derived_from", "acquisition_timestamp",
                    "normalization_version", "evaluation_version", "confidence_reason"):
            assert key in d

    def test_origin_source_is_string_in_dict(self):
        p = _provenance()
        d = p.to_dict()
        assert isinstance(d["origin_source"], str)

    def test_derived_from_is_list_in_dict(self):
        p = _provenance(derived_from=("ev1",))
        d = p.to_dict()
        assert isinstance(d["derived_from"], list)


# ── EvidenceItem ──────────────────────────────────────────────────────────────

class TestEvidenceItem:
    def test_frozen(self):
        ev = _evidence()
        with pytest.raises((AttributeError, TypeError)):
            ev.content = "changed"

    def test_state_field(self):
        ev = _evidence(state=KnowledgeState.NORMALIZED)
        assert ev.state == KnowledgeState.NORMALIZED

    def test_make_id_is_12_chars(self):
        assert len(EvidenceItem.make_id()) == 12

    def test_to_dict_contains_state(self):
        ev = _evidence(state=KnowledgeState.EVALUATED)
        d = ev.to_dict()
        assert d["state"] == "evaluated"


# ── ConfidenceSnapshot ────────────────────────────────────────────────────────

class TestConfidenceSnapshot:
    def test_frozen(self):
        s = ConfidenceSnapshot(stage="acquisition", value=0.75, reason="test")
        with pytest.raises((AttributeError, TypeError)):
            s.value = 0.9

    def test_to_dict(self):
        s = ConfidenceSnapshot(stage="evaluation", value=0.65, reason="ok")
        d = s.to_dict()
        assert d["stage"] == "evaluation"
        assert abs(d["value"] - 0.65) < 0.001
        assert "reason" in d


# ── KnowledgeClaim ────────────────────────────────────────────────────────────

class TestKnowledgeClaim:
    def test_frozen(self):
        c = _claim()
        with pytest.raises((AttributeError, TypeError)):
            c.claim = "changed"

    def test_supporting_ids_is_tuple(self):
        c = _claim()
        assert isinstance(c.supporting_ids, tuple)

    def test_has_provenance(self):
        c = _claim()
        assert isinstance(c.provenance, KnowledgeProvenance)

    def test_to_dict_includes_provenance(self):
        c = _claim()
        d = c.to_dict()
        assert "provenance" in d
        assert isinstance(d["provenance"], dict)


# ── KnowledgeQuality ─────────────────────────────────────────────────────────

class TestKnowledgeQuality:
    def test_frozen(self):
        q = _quality()
        with pytest.raises((AttributeError, TypeError)):
            q.score = 0.99

    def test_coverage_ratio_in_dict(self):
        q = _quality(coverage=0.5)
        d = q.to_dict()
        assert "coverage_ratio" in d
        assert abs(d["coverage_ratio"] - 0.5) < 0.001


# ── KnowledgePackage ──────────────────────────────────────────────────────────

class TestKnowledgePackage:
    def _make_package(self, **kw):
        defaults = dict(
            package_id            = KnowledgePackage.make_id(),
            summary               = "Test summary",
            claims                = (_claim(),),
            supporting_evidence   = (_evidence(),),
            conflicts             = (),
            confidence            = 0.75,
            confidence_history    = (
                ConfidenceSnapshot("acquisition", 0.7, "initial"),
                ConfidenceSnapshot("evaluation",  0.75, "scored"),
            ),
            knowledge_quality     = _quality(),
            citations             = ("ref1",),
            missing_information   = (),
            recommended_next_step = "proceed",
            analysis_time_ms      = 12.5,
            source_breakdown      = {"memory": 3},
            graph_snapshot        = {"graph_version": "1.0", "node_count": 2},
            reflection_notes      = (),
            metadata              = {},
        )
        defaults.update(kw)
        return KnowledgePackage(**defaults)

    def test_frozen(self):
        p = self._make_package()
        with pytest.raises((AttributeError, TypeError)):
            p.confidence = 0.99

    def test_reflection_notes_is_empty_tuple(self):
        p = self._make_package()
        assert p.reflection_notes == ()

    def test_confidence_history_is_tuple(self):
        p = self._make_package()
        assert isinstance(p.confidence_history, tuple)
        assert len(p.confidence_history) == 2

    def test_confidence_history_in_to_dict(self):
        p = self._make_package()
        d = p.to_dict()
        assert "confidence_history" in d
        assert isinstance(d["confidence_history"], list)
        assert d["confidence_history"][0]["stage"] == "acquisition"

    def test_reflection_notes_in_to_dict(self):
        p = self._make_package()
        d = p.to_dict()
        assert "reflection_notes" in d
        assert d["reflection_notes"] == []

    def test_make_id(self):
        pid = KnowledgePackage.make_id()
        assert len(pid) == 12


# ── KnowledgeAcquisitionReport ────────────────────────────────────────────────

class TestKnowledgeAcquisitionReport:
    def test_to_dict(self):
        from core.knowledge.defaults import KnowledgeSource
        r = KnowledgeAcquisitionReport(
            requested_sources   = [KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT],
            successful_sources  = [KnowledgeSource.MEMORY],
            unsupported_sources = [],
            failed_sources      = [KnowledgeSource.CONTEXT],
            total_time_ms       = 8.5,
            evidence_generated  = 4,
        )
        d = r.to_dict()
        assert d["evidence_generated"] == 4
        assert "memory" in d["requested_sources"]
        assert "context" in d["failed_sources"]
