"""
tests/test_acquisition_result.py
===================================
Tests for AcquisitionResult: immutability, helpers, serialisation.
"""
import pytest
import time
from core.knowledge.acquisition.result import AcquisitionResult
from core.knowledge.package import (
    EvidenceItem, KnowledgeState, KnowledgeAcquisitionReport, KnowledgeSource as _KS,
)
from core.knowledge.defaults import KnowledgeSource


def _make_evidence() -> EvidenceItem:
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = KnowledgeSource.MEMORY,
        title           = "Test",
        content         = "Content",
        citation        = "",
        timestamp       = time.time(),
        confidence      = 0.80,
        authority_score = 0.75,
        recency_score   = 0.90,
        state           = KnowledgeState.RAW,
        metadata        = {},
    )


def _make_report(n_items: int = 0) -> KnowledgeAcquisitionReport:
    return KnowledgeAcquisitionReport(
        requested_sources   = [KnowledgeSource.MEMORY],
        successful_sources  = [KnowledgeSource.MEMORY],
        unsupported_sources = [],
        failed_sources      = [],
        total_time_ms       = 10.0,
        evidence_generated  = n_items,
    )


def _make_result(n_items: int = 2, parallel: bool = False) -> AcquisitionResult:
    items = tuple(_make_evidence() for _ in range(n_items))
    return AcquisitionResult(
        result_id               = AcquisitionResult.make_id(),
        items                   = items,
        report                  = _make_report(n_items),
        adapter_timings         = {"memory": 5.0},
        adapter_failures        = {},
        adapter_evidence_counts = {"memory": n_items},
        parallel_used           = parallel,
        total_time_ms           = 10.0,
    )


class TestAcquisitionResultImmutability:
    def test_is_frozen(self):
        r = _make_result()
        with pytest.raises((AttributeError, TypeError)):
            r.items = ()  # type: ignore

    def test_items_is_tuple(self):
        r = _make_result(3)
        assert isinstance(r.items, tuple)

    def test_adapter_timings_is_dict(self):
        r = _make_result()
        assert isinstance(r.adapter_timings, dict)

    def test_adapter_failures_is_dict(self):
        r = _make_result()
        assert isinstance(r.adapter_failures, dict)

    def test_adapter_evidence_counts_is_dict(self):
        r = _make_result()
        assert isinstance(r.adapter_evidence_counts, dict)


class TestAcquisitionResultHelpers:
    def test_items_list_returns_list(self):
        r = _make_result(3)
        lst = r.items_list()
        assert isinstance(lst, list)
        assert len(lst) == 3

    def test_total_evidence_property(self):
        r = _make_result(5)
        assert r.total_evidence == 5

    def test_success_count(self):
        r = _make_result(2)
        assert r.success_count >= 1

    def test_failure_count_zero_on_success(self):
        r = _make_result()
        assert r.failure_count == 0

    def test_failure_count_non_zero_on_failure(self):
        r = AcquisitionResult(
            result_id               = AcquisitionResult.make_id(),
            items                   = (),
            report                  = _make_report(0),
            adapter_timings         = {"memory": 0.0},
            adapter_failures        = {"memory": "error"},
            adapter_evidence_counts = {"memory": 0},
            parallel_used           = False,
            total_time_ms           = 5.0,
        )
        assert r.failure_count == 1

    def test_parallel_used_false(self):
        r = _make_result(parallel=False)
        assert r.parallel_used is False

    def test_parallel_used_true(self):
        r = _make_result(parallel=True)
        assert r.parallel_used is True


class TestAcquisitionResultSerialization:
    def test_to_dict_returns_dict(self):
        r = _make_result()
        d = r.to_dict()
        assert isinstance(d, dict)

    def test_to_dict_json_serializable(self):
        import json
        r = _make_result(3)
        json.dumps(r.to_dict())

    def test_to_dict_contains_result_id(self):
        r = _make_result()
        assert "result_id" in r.to_dict()

    def test_to_dict_total_evidence(self):
        r = _make_result(4)
        assert r.to_dict()["total_evidence"] == 4

    def test_to_dict_no_secrets(self):
        r = _make_result()
        text = str(r.to_dict())
        for word in ("password", "api_key", "secret", "token"):
            assert word not in text.lower()


class TestAcquisitionResultEmpty:
    def test_empty_factory(self):
        r = AcquisitionResult.empty()
        assert r.total_evidence == 0
        assert r.failure_count == 0
        assert r.parallel_used is False

    def test_empty_items_list_empty(self):
        r = AcquisitionResult.empty()
        assert r.items_list() == []

    def test_empty_to_dict_serializable(self):
        import json
        json.dumps(AcquisitionResult.empty().to_dict())


class TestAcquisitionResultMakeId:
    def test_make_id_returns_string(self):
        assert isinstance(AcquisitionResult.make_id(), str)

    def test_make_id_unique(self):
        ids = {AcquisitionResult.make_id() for _ in range(100)}
        assert len(ids) == 100
