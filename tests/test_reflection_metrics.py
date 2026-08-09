"""
tests/test_reflection_metrics.py
==================================
Tests for ReflectionMetrics:
  thread-safe recording, counters, averages, quality distribution, reset.
"""
import threading
import pytest
from core.reflection.metrics  import ReflectionMetrics
from core.reflection.defaults import RecommendedAction


def _make_report(action=RecommendedAction.FINALIZE, quality=0.80, time_ms=1.0):
    class FakeReport:
        recommended_action = action
        quality_score      = quality
        reflection_time_ms = time_ms
    return FakeReport()


@pytest.fixture
def metrics():
    return ReflectionMetrics()


class TestInitialState:

    def test_starts_at_zero_reflections(self, metrics):
        d = metrics.to_dict()
        assert d["reflections"] == 0

    def test_starts_at_zero_avg_quality(self, metrics):
        d = metrics.to_dict()
        assert d["avg_quality"] == 0.0

    def test_starts_at_zero_avg_time(self, metrics):
        d = metrics.to_dict()
        assert d["avg_reflection_time_ms"] == 0.0

    def test_all_actions_start_at_zero(self, metrics):
        d = metrics.to_dict()
        for action in RecommendedAction:
            assert d["action_distribution"].get(action.value, 0) == 0


class TestRecording:

    def test_records_one_reflection(self, metrics):
        metrics.record(_make_report())
        assert metrics.to_dict()["reflections"] == 1

    def test_avg_quality_computed(self, metrics):
        metrics.record(_make_report(quality=0.80))
        metrics.record(_make_report(quality=0.60))
        d = metrics.to_dict()
        assert abs(d["avg_quality"] - 0.70) < 1e-4

    def test_avg_time_computed(self, metrics):
        metrics.record(_make_report(time_ms=2.0))
        metrics.record(_make_report(time_ms=4.0))
        d = metrics.to_dict()
        assert abs(d["avg_reflection_time_ms"] - 3.0) < 1e-3

    def test_action_distribution_tracked(self, metrics):
        metrics.record(_make_report(action=RecommendedAction.FINALIZE))
        metrics.record(_make_report(action=RecommendedAction.REVISE))
        metrics.record(_make_report(action=RecommendedAction.REVISE))
        d = metrics.to_dict()
        assert d["action_distribution"]["finalize"] == 1
        assert d["action_distribution"]["revise"]   == 2

    def test_convenience_counts(self, metrics):
        metrics.record(_make_report(action=RecommendedAction.REQUEST_CLARIFICATION))
        metrics.record(_make_report(action=RecommendedAction.ESCALATE))
        metrics.record(_make_report(action=RecommendedAction.FAIL))
        d = metrics.to_dict()
        assert d["clarification_requests"] == 1
        assert d["escalations"]            == 1
        assert d["failures"]               == 1


class TestQualityDistribution:

    @pytest.mark.parametrize("quality,expected_tier", [
        (0.95, "excellent"),
        (0.80, "good"),
        (0.60, "acceptable"),
        (0.30, "poor"),
        (0.05, "very_poor"),
    ])
    def test_quality_distribution_tier(self, metrics, quality, expected_tier):
        metrics.record(_make_report(quality=quality))
        d = metrics.to_dict()
        assert d["quality_distribution"][expected_tier] == 1


class TestReset:

    def test_reset_clears_all_counters(self, metrics):
        metrics.record(_make_report())
        metrics.record(_make_report())
        metrics.reset()
        d = metrics.to_dict()
        assert d["reflections"]  == 0
        assert d["avg_quality"]  == 0.0

    def test_reset_then_record(self, metrics):
        metrics.record(_make_report(quality=0.5))
        metrics.reset()
        metrics.record(_make_report(quality=0.8))
        d = metrics.to_dict()
        assert d["reflections"] == 1
        assert abs(d["avg_quality"] - 0.8) < 1e-4


class TestThreadSafety:

    def test_concurrent_records(self, metrics):
        n_threads = 20
        n_each    = 50

        def worker():
            for _ in range(n_each):
                metrics.record(_make_report(quality=0.75))

        threads = [threading.Thread(target=worker) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        d = metrics.to_dict()
        assert d["reflections"] == n_threads * n_each


class TestToDict:

    def test_to_dict_is_serialisable(self, metrics):
        import json
        metrics.record(_make_report())
        json.dumps(metrics.to_dict())   # Should not raise

    def test_to_dict_has_version(self, metrics):
        from core.reflection.defaults import REFLECTION_VERSION
        d = metrics.to_dict()
        assert d["reflection_version"] == REFLECTION_VERSION


class TestNeverRaises:

    def test_record_broken_report(self, metrics):
        class BrokenReport:
            @property
            def quality_score(self):
                raise RuntimeError("broken")
            recommended_action = RecommendedAction.FINALIZE
            reflection_time_ms = 0.0
        try:
            metrics.record(BrokenReport())
        except Exception as e:
            pytest.fail(f"record() raised: {e}")
