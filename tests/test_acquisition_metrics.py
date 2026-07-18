"""
tests/test_acquisition_metrics.py
====================================
Tests for AcquisitionMetrics: counters, rolling averages, reset, serialisation.
"""
import pytest
import threading
from core.knowledge.acquisition.metrics import AcquisitionMetrics


def _record(m: AcquisitionMetrics, **kwargs):
    defaults = dict(
        adapter_timings         = {"memory": 5.0},
        adapter_evidence_counts = {"memory": 2},
        adapter_failure_names   = {},
        parallel_used           = False,
        total_time_ms           = 10.0,
        documents_scanned       = 0,
        files_scanned           = 0,
    )
    defaults.update(kwargs)
    m.record_run(**defaults)


class TestAcquisitionMetricsCounters:
    def test_initial_state_zero(self):
        m = AcquisitionMetrics()
        assert m.total_runs    == 0
        assert m.total_evidence == 0
        assert m.parallel_runs  == 0
        assert m.sequential_runs == 0

    def test_record_increments_total_runs(self):
        m = AcquisitionMetrics()
        _record(m)
        assert m.total_runs == 1

    def test_record_increments_total_evidence(self):
        m = AcquisitionMetrics()
        _record(m, adapter_evidence_counts={"memory": 5})
        assert m.total_evidence == 5

    def test_record_parallel_true_increments_parallel_runs(self):
        m = AcquisitionMetrics()
        _record(m, parallel_used=True)
        assert m.parallel_runs  == 1
        assert m.sequential_runs == 0

    def test_record_parallel_false_increments_sequential(self):
        m = AcquisitionMetrics()
        _record(m, parallel_used=False)
        assert m.sequential_runs == 1
        assert m.parallel_runs   == 0

    def test_record_failures_counted(self):
        m = AcquisitionMetrics()
        _record(m, adapter_failure_names={"memory": "error"})
        assert m.adapter_failures.get("memory") == 1

    def test_multiple_failures_accumulate(self):
        m = AcquisitionMetrics()
        _record(m, adapter_failure_names={"memory": "err1"})
        _record(m, adapter_failure_names={"memory": "err2"})
        assert m.adapter_failures.get("memory") == 2

    def test_documents_scanned_accumulated(self):
        m = AcquisitionMetrics()
        _record(m, documents_scanned=3)
        _record(m, documents_scanned=4)
        assert m.documents_scanned == 7

    def test_files_scanned_accumulated(self):
        m = AcquisitionMetrics()
        _record(m, files_scanned=10)
        assert m.files_scanned == 10


class TestAcquisitionMetricsAverages:
    def test_avg_acquisition_time(self):
        m = AcquisitionMetrics()
        _record(m, total_time_ms=10.0)
        _record(m, total_time_ms=20.0)
        assert abs(m.avg_acquisition_time_ms - 15.0) < 0.1

    def test_avg_adapter_latency(self):
        m = AcquisitionMetrics()
        _record(m, adapter_timings={"memory": 8.0})
        _record(m, adapter_timings={"memory": 12.0})
        assert abs(m.avg_adapter_latency_ms("memory") - 10.0) < 0.1

    def test_avg_adapter_latency_unknown(self):
        m = AcquisitionMetrics()
        assert m.avg_adapter_latency_ms("nonexistent") == 0.0

    def test_parallel_efficiency_zero_when_no_runs(self):
        m = AcquisitionMetrics()
        assert m.parallel_efficiency == 0.0

    def test_parallel_efficiency_1_when_all_parallel(self):
        m = AcquisitionMetrics()
        _record(m, parallel_used=True)
        _record(m, parallel_used=True)
        assert abs(m.parallel_efficiency - 1.0) < 0.01

    def test_adapter_failure_rate_zero_on_success(self):
        m = AcquisitionMetrics()
        _record(m)
        assert m.adapter_failure_rate("memory") == 0.0

    def test_adapter_failure_rate_1_when_all_fail(self):
        m = AcquisitionMetrics()
        _record(m, adapter_timings={"memory": 0.0},
                adapter_failure_names={"memory": "err"})
        assert abs(m.adapter_failure_rate("memory") - 1.0) < 0.01


class TestAcquisitionMetricsReset:
    def test_reset_clears_all_counters(self):
        m = AcquisitionMetrics()
        _record(m, adapter_evidence_counts={"memory": 5})
        _record(m, parallel_used=True)
        m.reset()
        assert m.total_runs      == 0
        assert m.total_evidence  == 0
        assert m.parallel_runs   == 0
        assert m.adapter_requests == {}
        assert m.adapter_evidence == {}

    def test_reset_clears_rolling_averages(self):
        m = AcquisitionMetrics()
        _record(m, total_time_ms=50.0)
        m.reset()
        assert m.avg_acquisition_time_ms == 0.0


class TestAcquisitionMetricsSerialization:
    def test_to_dict_returns_dict(self):
        m = AcquisitionMetrics()
        _record(m)
        d = m.to_dict()
        assert isinstance(d, dict)

    def test_to_dict_json_serializable(self):
        import json
        m = AcquisitionMetrics()
        _record(m)
        json.dumps(m.to_dict())

    def test_to_dict_contains_per_adapter(self):
        m = AcquisitionMetrics()
        _record(m, adapter_timings={"memory": 5.0},
                adapter_evidence_counts={"memory": 3})
        d = m.to_dict()
        assert "per_adapter" in d
        assert "memory" in d["per_adapter"]


class TestAcquisitionMetricsThreadSafety:
    def test_concurrent_records(self):
        m    = AcquisitionMetrics()
        errs = []

        def _rec():
            try:
                _record(m, adapter_evidence_counts={"memory": 1})
            except Exception as e:
                errs.append(e)

        threads = [threading.Thread(target=_rec) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errs == []
        assert m.total_runs == 50
