"""
core/document_intelligence/metrics.py
=======================================
DocumentMetrics — thread-safe counters for the Document Intelligence Engine.

Tracks:
- documents parsed (per format)
- pages processed
- tables extracted
- images extracted
- chunks created
- sections detected
- parse failures
- average parse time (rolling)

Design rules
------------
* Thread-safe via threading.Lock.
* Never raises.
* reset() clears all counters.
* to_dict() produces a JSON-serialisable summary.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict

__all__ = ["DocumentMetrics"]

_log = logging.getLogger("orbit.document_intelligence.metrics")


class DocumentMetrics:
    """
    Thread-safe metrics collector for the Document Intelligence Engine.

    Usage
    -----
    >>> m = DocumentMetrics()
    >>> m.record_parse(fmt="markdown", pages=1, tables=2, images=3,
    ...                sections=4, chunks=8, time_ms=5.3)
    >>> print(m.documents_parsed)
    1
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reset_counters()

    def _reset_counters(self) -> None:
        self._documents_parsed:   int   = 0
        self._pages_processed:    int   = 0
        self._tables_extracted:   int   = 0
        self._images_extracted:   int   = 0
        self._chunks_created:     int   = 0
        self._sections_detected:  int   = 0
        self._parse_failures:     int   = 0
        self._total_time_ms:      float = 0.0
        self._format_counts:      Dict[str, int] = {}

    # ── Public counters ───────────────────────────────────────────────────────

    @property
    def documents_parsed(self) -> int:
        with self._lock:
            return self._documents_parsed

    @property
    def pages_processed(self) -> int:
        with self._lock:
            return self._pages_processed

    @property
    def tables_extracted(self) -> int:
        with self._lock:
            return self._tables_extracted

    @property
    def images_extracted(self) -> int:
        with self._lock:
            return self._images_extracted

    @property
    def chunks_created(self) -> int:
        with self._lock:
            return self._chunks_created

    @property
    def sections_detected(self) -> int:
        with self._lock:
            return self._sections_detected

    @property
    def parse_failures(self) -> int:
        with self._lock:
            return self._parse_failures

    @property
    def avg_parse_time_ms(self) -> float:
        with self._lock:
            if self._documents_parsed == 0:
                return 0.0
            return self._total_time_ms / self._documents_parsed

    # ── Mutation ──────────────────────────────────────────────────────────────

    def record_parse(
        self,
        fmt:      str,
        pages:    int   = 0,
        tables:   int   = 0,
        images:   int   = 0,
        sections: int   = 0,
        chunks:   int   = 0,
        time_ms:  float = 0.0,
    ) -> None:
        """Record a successful document parse."""
        with self._lock:
            self._documents_parsed  += 1
            self._pages_processed   += pages
            self._tables_extracted  += tables
            self._images_extracted  += images
            self._chunks_created    += chunks
            self._sections_detected += sections
            self._total_time_ms     += time_ms
            self._format_counts[fmt] = self._format_counts.get(fmt, 0) + 1

    def record_failure(self, fmt: str = "unknown") -> None:
        """Record a parse failure."""
        with self._lock:
            self._parse_failures += 1
            fail_key = f"{fmt}_failures"
            self._format_counts[fail_key] = self._format_counts.get(fail_key, 0) + 1

    def reset(self) -> None:
        """Reset all counters to zero."""
        with self._lock:
            self._reset_counters()

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "documents_parsed":  self._documents_parsed,
                "pages_processed":   self._pages_processed,
                "tables_extracted":  self._tables_extracted,
                "images_extracted":  self._images_extracted,
                "chunks_created":    self._chunks_created,
                "sections_detected": self._sections_detected,
                "parse_failures":    self._parse_failures,
                "avg_parse_time_ms": round(self._total_time_ms / max(self._documents_parsed, 1), 3),
                "by_format":         dict(self._format_counts),
            }
