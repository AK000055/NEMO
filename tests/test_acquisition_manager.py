"""
tests/test_acquisition_manager.py
====================================
Tests for AcquisitionManager: parallel, sequential, failure isolation,
empty results, timeout handling.
"""
import pytest
import time
from typing import Any, List, Optional
from core.knowledge.acquisition.manager  import AcquisitionManager
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.acquisition.base    import BaseAdapter
from core.knowledge.acquisition.result  import AcquisitionResult
from core.knowledge.defaults            import KnowledgeSource
from core.knowledge.package             import EvidenceItem, KnowledgeState
from core.knowledge.request             import KnowledgeRequest


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_evidence(source_name: str = "memory") -> EvidenceItem:
    try:
        src = KnowledgeSource(source_name)
    except ValueError:
        src = KnowledgeSource.MEMORY
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = src,
        title           = "Test evidence",
        content         = "Test content",
        citation        = "",
        timestamp       = time.time(),
        confidence      = 0.80,
        authority_score = 0.75,
        recency_score   = 0.90,
        state           = KnowledgeState.RAW,
        metadata        = {},
    )


def _make_adapter(name: str, returns: int = 1, raises: bool = False,
                  sleep_s: float = 0.0, parallel: bool = True, priority: int = 10):
    class _A(BaseAdapter):
        source_name       = name
        supports_parallel = parallel

        def acquire(self, goal, runtime, request=None):
            if sleep_s:
                time.sleep(sleep_s)
            if raises:
                raise RuntimeError(f"{name} intentional failure")
            return [_make_evidence(name) for _ in range(returns)]

    a = _A()
    a.__class__.priority = priority
    return a


def _make_registry(*adapters) -> AdapterRegistry:
    r = AdapterRegistry()
    for a in adapters:
        r.register(a)
    return r


def _make_request(sources=None) -> KnowledgeRequest:
    sources = sources or (KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
    return KnowledgeRequest(
        request_id                  = KnowledgeRequest.make_id(),
        goal                        = "test goal",
        sub_questions               = ("sub?",),
        required_sources            = sources,
        optional_sources            = (),
        max_sources                 = 5,
        requires_recency            = False,
        requires_multiple_sources   = False,
        requires_citations          = False,
        requires_conflict_detection = False,
        requires_validation         = False,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestAcquisitionManagerSequential:
    def test_sequential_returns_evidence(self):
        r   = _make_registry(_make_adapter("memory", returns=2))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        assert isinstance(res, AcquisitionResult)
        assert res.total_evidence == 2

    def test_sequential_multiple_adapters(self):
        r = _make_registry(
            _make_adapter("memory",  returns=3, priority=10),
            _make_adapter("context", returns=2, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(), None)
        assert res.total_evidence == 5

    def test_sequential_one_failure_does_not_stop_others(self):
        r = _make_registry(
            _make_adapter("memory",  returns=2, raises=False, priority=10),
            _make_adapter("context", returns=0, raises=True,  priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(), None)
        assert res.total_evidence == 2
        assert "context" in res.adapter_failures

    def test_sequential_all_fail_returns_empty(self):
        r = _make_registry(
            _make_adapter("memory",  raises=True, priority=10),
            _make_adapter("context", raises=True, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(), None)
        assert res.total_evidence == 0
        assert res.failure_count == 2


class TestAcquisitionManagerParallel:
    def test_parallel_returns_evidence(self):
        r = _make_registry(
            _make_adapter("memory",  returns=3, parallel=True, priority=10),
            _make_adapter("context", returns=2, parallel=True, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": True})
        res = mgr.run(_make_request(), None)
        assert res.parallel_used is True
        assert res.total_evidence == 5

    def test_parallel_one_failure_isolated(self):
        r = _make_registry(
            _make_adapter("memory",  returns=3, raises=False, parallel=True, priority=10),
            _make_adapter("context", returns=0, raises=True,  parallel=True, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": True})
        res = mgr.run(_make_request(), None)
        assert res.total_evidence == 3
        assert "context" in res.adapter_failures

    def test_parallel_faster_than_sequential_estimate(self):
        SLEEP = 0.05
        r = _make_registry(
            _make_adapter("memory",  returns=1, sleep_s=SLEEP, parallel=True, priority=10),
            _make_adapter("context", returns=1, sleep_s=SLEEP, parallel=True, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": True})
        t0  = time.perf_counter()
        res = mgr.run(_make_request(), None)
        elapsed = time.perf_counter() - t0
        # Parallel should finish well under 2x the single adapter time
        assert elapsed < SLEEP * 2.5

    def test_sequential_fallback_when_adapter_not_parallel(self):
        r = _make_registry(
            _make_adapter("memory",  parallel=False, priority=10),
            _make_adapter("context", parallel=True,  priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": True})
        res = mgr.run(_make_request(), None)
        assert res.parallel_used is False


class TestAcquisitionManagerNeverRaises:
    def test_no_adapters_returns_empty_result(self):
        r   = AdapterRegistry()
        mgr = AcquisitionManager(r, config={})
        res = mgr.run(_make_request(), None)
        assert isinstance(res, AcquisitionResult)
        assert res.total_evidence == 0

    def test_unknown_source_in_request(self):
        r   = AdapterRegistry()
        mgr = AcquisitionManager(r, config={})
        req = _make_request(sources=(KnowledgeSource.WEB,))
        res = mgr.run(req, None)
        assert isinstance(res, AcquisitionResult)


class TestAcquisitionManagerResult:
    def test_result_has_timings(self):
        r   = _make_registry(_make_adapter("memory", returns=1))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        assert "memory" in res.adapter_timings
        assert res.adapter_timings["memory"] >= 0

    def test_result_has_evidence_counts(self):
        r   = _make_registry(_make_adapter("memory", returns=3))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        assert res.adapter_evidence_counts.get("memory") == 3

    def test_result_is_frozen(self):
        r   = _make_registry(_make_adapter("memory", returns=1))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        with pytest.raises((AttributeError, TypeError)):
            res.items = ()  # type: ignore

    def test_result_to_dict_json_serializable(self):
        import json
        r   = _make_registry(_make_adapter("memory", returns=1))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        res = mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        json.dumps(res.to_dict())


class TestAcquisitionManagerMetrics:
    def test_metrics_updated_after_run(self):
        r   = _make_registry(_make_adapter("memory", returns=1))
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        mgr.run(_make_request(sources=(KnowledgeSource.MEMORY,)), None)
        m = mgr.metrics
        assert m.total_runs == 1
        assert m.total_evidence >= 1

    def test_metrics_record_failures(self):
        r = _make_registry(
            _make_adapter("memory",  raises=True,  priority=10),
            _make_adapter("context", raises=False, returns=2, priority=20),
        )
        mgr = AcquisitionManager(r, config={"parallel_enabled": False})
        mgr.run(_make_request(), None)
        m = mgr.metrics
        assert m.adapter_failures.get("memory", 0) >= 1
