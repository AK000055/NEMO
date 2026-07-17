"""
tests/test_model_routing_reliability.py
=========================================
Tests for ModelPerformanceStore — EWMA, cold-start, decay, thread-safety.
"""
import math
import threading
import pytest
from core.model_routing.reliability import ModelPerformanceStore


class TestModelPerformanceStoreInit:
    def test_default_cold_start_score(self):
        store = ModelPerformanceStore()
        assert math.isclose(store.cold_start_score, 0.7, rel_tol=1e-9)

    def test_default_ewma_decay(self):
        store = ModelPerformanceStore()
        assert math.isclose(store.ewma_decay, 0.9, rel_tol=1e-9)

    def test_invalid_decay_raises(self):
        with pytest.raises(ValueError, match="ewma_decay"):
            ModelPerformanceStore(ewma_decay=0.0)
        with pytest.raises(ValueError, match="ewma_decay"):
            ModelPerformanceStore(ewma_decay=1.0)

    def test_invalid_cold_start_raises(self):
        with pytest.raises(ValueError, match="cold_start_score"):
            ModelPerformanceStore(cold_start_score=-0.1)
        with pytest.raises(ValueError, match="cold_start_score"):
            ModelPerformanceStore(cold_start_score=1.1)

    def test_empty_store_len_0(self):
        store = ModelPerformanceStore()
        assert len(store) == 0


class TestColdStart:
    def test_unobserved_model_returns_cold_start(self):
        store = ModelPerformanceStore()
        score = store.get_reliability_score("gemini", "gemini-2.0-flash")
        assert math.isclose(score, 0.7, rel_tol=1e-9)

    def test_get_record_returns_none_for_unobserved(self):
        store = ModelPerformanceStore()
        assert store.get_record("gemini", "gemini-2.0-flash") is None


class TestRecordOutcome:
    def test_single_success_raises_score_above_cold(self):
        store = ModelPerformanceStore(ewma_decay=0.9, cold_start_score=0.7)
        store.record_outcome("nvidia", "meta/llama-3.1-70b-instruct", success=True, latency_s=0.5)
        score = store.get_reliability_score("nvidia", "meta/llama-3.1-70b-instruct")
        # EWMA: 0.9 * 0.7 + 0.1 * 1.0 = 0.63 + 0.10 = 0.73
        assert score > 0.7

    def test_single_failure_lowers_score(self):
        store = ModelPerformanceStore(ewma_decay=0.9, cold_start_score=0.7)
        store.record_outcome("nvidia", "model-x", success=False, latency_s=0.5)
        score = store.get_reliability_score("nvidia", "model-x")
        # EWMA: 0.9 * 0.7 + 0.1 * 0.0 = 0.63
        assert score < 0.7

    def test_all_successes_score_approaches_1(self):
        store = ModelPerformanceStore(ewma_decay=0.9, cold_start_score=0.0)
        for _ in range(100):
            store.record_outcome("gemini", "m1", success=True, latency_s=0.1)
        score = store.get_reliability_score("gemini", "m1")
        assert score > 0.95

    def test_all_failures_score_approaches_0(self):
        store = ModelPerformanceStore(ewma_decay=0.9, cold_start_score=1.0)
        for _ in range(100):
            store.record_outcome("gemini", "m1", success=False, latency_s=0.1)
        score = store.get_reliability_score("gemini", "m1")
        assert score < 0.05

    def test_score_clamped_to_0_1(self):
        store = ModelPerformanceStore()
        for _ in range(200):
            store.record_outcome("gemini", "m", success=True, latency_s=0.1)
        assert 0.0 <= store.get_reliability_score("gemini", "m") <= 1.0

    def test_error_category_tracked(self):
        from core.providers.base import ProviderErrorCategory
        store = ModelPerformanceStore()
        store.record_outcome("nvidia", "m", success=False, latency_s=0.1,
                             error_category=ProviderErrorCategory.RATE_LIMITED)
        rec = store.get_record("nvidia", "m")
        assert rec is not None
        assert "RATE_LIMITED" in rec["error_counts"]

    def test_provider_normalized_to_lowercase(self):
        store = ModelPerformanceStore()
        store.record_outcome("NVIDIA", "model-x", success=True, latency_s=0.1)
        score = store.get_reliability_score("nvidia", "model-x")
        assert score > 0.0  # was recorded

    def test_multiple_models_independent(self):
        store = ModelPerformanceStore()
        for _ in range(20):
            store.record_outcome("gemini", "m1", success=True, latency_s=0.1)
        for _ in range(20):
            store.record_outcome("gemini", "m2", success=False, latency_s=0.1)
        s1 = store.get_reliability_score("gemini", "m1")
        s2 = store.get_reliability_score("gemini", "m2")
        assert s1 > s2


class TestListRecords:
    def test_list_records_sorted(self):
        store = ModelPerformanceStore()
        store.record_outcome("nvidia", "b-model", success=True, latency_s=0.1)
        store.record_outcome("gemini", "a-model", success=True, latency_s=0.1)
        records = store.list_records()
        assert records[0]["provider"] == "gemini"
        assert records[1]["provider"] == "nvidia"

    def test_list_records_to_dict_structure(self):
        store = ModelPerformanceStore()
        store.record_outcome("gemini", "m", success=True, latency_s=0.2)
        records = store.list_records()
        assert len(records) == 1
        d = records[0]
        for key in ("provider", "model_id", "ewma_score", "total_requests",
                    "successes", "failures", "avg_latency_s"):
            assert key in d


class TestReset:
    def test_reset_all(self):
        store = ModelPerformanceStore()
        store.record_outcome("gemini", "m1", success=True, latency_s=0.1)
        store.record_outcome("nvidia", "m2", success=True, latency_s=0.1)
        count = store.reset()
        assert count == 2
        assert len(store) == 0

    def test_reset_by_provider(self):
        store = ModelPerformanceStore()
        store.record_outcome("gemini", "m1", success=True, latency_s=0.1)
        store.record_outcome("nvidia", "m2", success=True, latency_s=0.1)
        count = store.reset(provider="gemini")
        assert count == 1
        assert len(store) == 1

    def test_reset_specific_model(self):
        store = ModelPerformanceStore()
        store.record_outcome("nvidia", "m1", success=True, latency_s=0.1)
        store.record_outcome("nvidia", "m2", success=True, latency_s=0.1)
        count = store.reset(provider="nvidia", model_id="m1")
        assert count == 1
        assert len(store) == 1


class TestThreadSafety:
    def test_concurrent_record_outcome_no_crash(self):
        store = ModelPerformanceStore()
        errors = []

        def worker(i: int) -> None:
            try:
                for _ in range(50):
                    store.record_outcome("gemini", f"model-{i%3}", success=(i%2==0), latency_s=0.01)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Thread safety errors: {errors}"

    def test_concurrent_reads_no_crash(self):
        store = ModelPerformanceStore()
        store.record_outcome("gemini", "m", success=True, latency_s=0.1)
        errors = []

        def reader() -> None:
            try:
                for _ in range(50):
                    store.get_reliability_score("gemini", "m")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
