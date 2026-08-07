"""
tests/test_document_metrics.py
================================
Unit tests for DocumentMetrics — counters, thread safety, reset.
"""
import threading
import pytest

from core.document_intelligence.metrics import DocumentMetrics


@pytest.fixture
def metrics():
    return DocumentMetrics()


class TestDocumentMetricsBasic:

    def test_initial_state_zero(self, metrics):
        assert metrics.documents_parsed   == 0
        assert metrics.pages_processed    == 0
        assert metrics.tables_extracted   == 0
        assert metrics.images_extracted   == 0
        assert metrics.chunks_created     == 0
        assert metrics.sections_detected  == 0
        assert metrics.parse_failures     == 0
        assert metrics.avg_parse_time_ms  == 0.0

    def test_record_parse_increments_counters(self, metrics):
        metrics.record_parse(
            fmt="markdown", pages=3, tables=2, images=1,
            sections=5, chunks=10, time_ms=7.5,
        )
        assert metrics.documents_parsed  == 1
        assert metrics.pages_processed   == 3
        assert metrics.tables_extracted  == 2
        assert metrics.images_extracted  == 1
        assert metrics.sections_detected == 5
        assert metrics.chunks_created    == 10

    def test_record_failure_increments(self, metrics):
        metrics.record_failure("pdf")
        assert metrics.parse_failures == 1

    def test_multiple_records_accumulate(self, metrics):
        for _ in range(5):
            metrics.record_parse(fmt="txt", pages=1, tables=0,
                                 images=0, sections=2, chunks=3, time_ms=4.0)
        assert metrics.documents_parsed == 5
        assert metrics.sections_detected == 10
        assert metrics.chunks_created == 15

    def test_avg_parse_time_correct(self, metrics):
        metrics.record_parse("txt", time_ms=10.0)
        metrics.record_parse("md",  time_ms=20.0)
        # Average = (10 + 20) / 2 = 15.0
        avg = metrics.avg_parse_time_ms
        assert abs(avg - 15.0) < 0.01

    def test_avg_parse_time_zero_before_any_parse(self, metrics):
        assert metrics.avg_parse_time_ms == 0.0

    def test_format_counts_tracked(self, metrics):
        metrics.record_parse("markdown")
        metrics.record_parse("markdown")
        metrics.record_parse("txt")
        d = metrics.to_dict()
        assert d["by_format"].get("markdown", 0) == 2
        assert d["by_format"].get("txt", 0) == 1

    def test_reset_clears_all(self, metrics):
        metrics.record_parse("txt", pages=5, tables=1, images=1,
                             sections=3, chunks=6, time_ms=10.0)
        metrics.record_failure("pdf")
        metrics.reset()
        assert metrics.documents_parsed  == 0
        assert metrics.parse_failures    == 0
        assert metrics.avg_parse_time_ms == 0.0

    def test_to_dict_keys(self, metrics):
        d = metrics.to_dict()
        for key in ("documents_parsed", "pages_processed", "tables_extracted",
                    "images_extracted", "chunks_created", "sections_detected",
                    "parse_failures", "avg_parse_time_ms", "by_format"):
            assert key in d

    def test_to_dict_values_types(self, metrics):
        metrics.record_parse("html", pages=2, tables=3, images=5,
                             sections=8, chunks=12, time_ms=20.0)
        d = metrics.to_dict()
        assert isinstance(d["documents_parsed"],  int)
        assert isinstance(d["avg_parse_time_ms"], float)
        assert isinstance(d["by_format"],         dict)


class TestDocumentMetricsThreadSafety:

    def test_concurrent_record_parse(self):
        metrics = DocumentMetrics()
        n       = 100

        def worker():
            for _ in range(n):
                metrics.record_parse("txt", pages=1, sections=1, chunks=2, time_ms=1.0)

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert metrics.documents_parsed == n * 10
        assert metrics.chunks_created   == n * 10 * 2

    def test_concurrent_failure_record(self):
        metrics = DocumentMetrics()
        n       = 50

        def worker():
            for _ in range(n):
                metrics.record_failure("pdf")

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert metrics.parse_failures == n * 5

    def test_concurrent_reset_does_not_raise(self):
        metrics = DocumentMetrics()

        def recorder():
            for _ in range(50):
                metrics.record_parse("txt", pages=1, chunks=2, time_ms=1.0)

        def resetter():
            for _ in range(10):
                metrics.reset()

        threads = (
            [threading.Thread(target=recorder) for _ in range(5)]
            + [threading.Thread(target=resetter) for _ in range(2)]
        )
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # Should not raise or deadlock
        assert isinstance(metrics.to_dict(), dict)
