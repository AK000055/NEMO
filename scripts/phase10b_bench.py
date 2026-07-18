"""
scripts/phase10b_bench.py
==========================
Phase 10B Acquisition Layer performance benchmark.

Scenarios
---------
1. Memory-only sequential (1000 runs)
2. Context-only sequential (1000 runs)
3. Memory + Context parallel (1000 runs)
4. Document adapter with temp files (100 runs)
5. Mixed adapters (all 5), parallel (200 runs)

Targets
-------
* Memory-only     : median < 5ms
* Context-only    : median < 5ms
* Parallel 2-way  : median < 10ms
* Document (100)  : median < 20ms
* Mixed parallel  : median < 15ms

Usage
-----
    python scripts/phase10b_bench.py
"""
from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import List

# Allow imports from project root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.knowledge.acquisition.manager  import AcquisitionManager
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.adapters.context     import ContextAdapter
from core.knowledge.adapters.document    import LocalDocumentAdapter
from core.knowledge.adapters.files       import LocalFileAdapter
from core.knowledge.adapters.memory      import MemoryAdapter
from core.knowledge.adapters.web         import WebAdapter
from core.knowledge.defaults             import KnowledgeSource
from core.knowledge.request             import KnowledgeRequest

# ── Helpers ───────────────────────────────────────────────────────────────────

SEPARATOR = "-" * 72


def _make_request(sources) -> KnowledgeRequest:
    return KnowledgeRequest(
        request_id                  = KnowledgeRequest.make_id(),
        goal                        = "benchmark goal",
        sub_questions               = ("What are the relevant facts?",),
        required_sources            = sources,
        optional_sources            = (),
        max_sources                 = 5,
        requires_recency            = False,
        requires_multiple_sources   = False,
        requires_citations          = False,
        requires_conflict_detection = False,
        requires_validation         = False,
    )


def _percentile(data: List[float], p: int) -> float:
    if not data:
        return 0.0
    sorted_data = sorted(data)
    idx = max(0, int(len(sorted_data) * p / 100) - 1)
    return sorted_data[idx]


def _run_scenario(name: str, mgr: AcquisitionManager, request: KnowledgeRequest,
                  n: int, runtime=None) -> None:
    latencies = []
    errors    = 0

    # Warm-up
    for _ in range(min(5, n // 10)):
        mgr.run(request, runtime)

    for _ in range(n):
        t0  = time.perf_counter()
        res = mgr.run(request, runtime)
        ms  = (time.perf_counter() - t0) * 1000
        latencies.append(ms)
        if res.failure_count > 0:
            errors += 1

    if not latencies:
        print(f"  {name}: NO DATA")
        return

    median = statistics.median(latencies)
    p95    = _percentile(latencies, 95)
    p99    = _percentile(latencies, 99)
    avg_ev = (
        sum(mgr.metrics.adapter_evidence.values()) / n
        if mgr.metrics.adapter_evidence else 0
    )

    print(f"\n  {name}")
    print(f"    Runs         : {n}")
    print(f"    Median       : {median:.3f} ms")
    print(f"    P95          : {p95:.3f} ms")
    print(f"    P99          : {p99:.3f} ms")
    print(f"    Min          : {min(latencies):.3f} ms")
    print(f"    Max          : {max(latencies):.3f} ms")
    print(f"    Errors       : {errors}")
    print(f"    Avg evidence : {avg_ev:.1f} items/run")


# ── Registry builders ─────────────────────────────────────────────────────────

def _registry_memory_only() -> AdapterRegistry:
    r = AdapterRegistry()
    r.register(MemoryAdapter())
    return r


def _registry_context_only() -> AdapterRegistry:
    r = AdapterRegistry()
    r.register(ContextAdapter())
    return r


def _registry_mem_ctx() -> AdapterRegistry:
    r = AdapterRegistry()
    r.register(MemoryAdapter())
    r.register(ContextAdapter())
    return r


def _registry_document(tmp_dir: str) -> AdapterRegistry:
    r = AdapterRegistry()
    r.register(LocalDocumentAdapter(config={
        "document_search_paths": [tmp_dir],
        "max_documents_per_call": 5,
        "enabled": True,
    }))
    return r


def _registry_all(tmp_dir: str) -> AdapterRegistry:
    r = AdapterRegistry()
    r.register(MemoryAdapter())
    r.register(ContextAdapter())
    r.register(LocalDocumentAdapter(config={
        "document_search_paths": [tmp_dir],
        "max_documents_per_call": 3,
        "enabled": True,
    }))
    r.register(LocalFileAdapter(config={
        "file_search_paths": [tmp_dir],
        "max_files_per_call": 3,
        "enabled": True,
    }))
    r.register(WebAdapter())  # disabled by default
    return r


# ── Temp files setup ──────────────────────────────────────────────────────────

def _setup_temp_files(tmp_dir: str) -> None:
    """Create a few test documents and files in tmp_dir."""
    for i in range(5):
        (Path(tmp_dir) / f"notes_{i}.txt").write_text(
            f"Note {i}: benchmark content for acquisition layer test.\n" * 10,
            encoding="utf-8",
        )
    (Path(tmp_dir) / "config.json").write_text(
        '{"setting": "value", "count": 42}', encoding="utf-8"
    )
    (Path(tmp_dir) / "readme.md").write_text(
        "# Benchmark\nTest content for LocalDocumentAdapter.\n" * 5,
        encoding="utf-8",
    )


# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    print(f"\n{'=' * 72}")
    print("  ORBIT Phase 10B — Acquisition Layer Benchmark")
    print(f"{'=' * 72}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        _setup_temp_files(tmp_dir)

        # Scenario 1: Memory-only, sequential
        mgr1 = AcquisitionManager(
            _registry_memory_only(),
            config={"parallel_enabled": False}
        )
        _run_scenario(
            "Scenario 1 — Memory-only (sequential, 1000 runs)",
            mgr1,
            _make_request((KnowledgeSource.MEMORY,)),
            n=1000,
        )

        # Scenario 2: Context-only, sequential
        mgr2 = AcquisitionManager(
            _registry_context_only(),
            config={"parallel_enabled": False}
        )
        _run_scenario(
            "Scenario 2 — Context-only (sequential, 1000 runs)",
            mgr2,
            _make_request((KnowledgeSource.CONTEXT,)),
            n=1000,
        )

        # Scenario 3: Memory + Context, parallel
        mgr3 = AcquisitionManager(
            _registry_mem_ctx(),
            config={"parallel_enabled": True, "maximum_parallel": 2}
        )
        _run_scenario(
            "Scenario 3 — Memory + Context (parallel, 1000 runs)",
            mgr3,
            _make_request((KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)),
            n=1000,
        )

        # Scenario 4: Document adapter
        mgr4 = AcquisitionManager(
            _registry_document(tmp_dir),
            config={"parallel_enabled": False}
        )
        _run_scenario(
            "Scenario 4 — LocalDocumentAdapter (100 runs, 5 docs/call)",
            mgr4,
            _make_request((KnowledgeSource.DOCUMENT,)),
            n=100,
        )

        # Scenario 5: All adapters, parallel
        mgr5 = AcquisitionManager(
            _registry_all(tmp_dir),
            config={"parallel_enabled": True, "maximum_parallel": 4}
        )
        _run_scenario(
            "Scenario 5 — All adapters (parallel, 200 runs)",
            mgr5,
            _make_request((
                KnowledgeSource.MEMORY,
                KnowledgeSource.CONTEXT,
                KnowledgeSource.DOCUMENT,
                KnowledgeSource.LOCAL_FILES,
            )),
            n=200,
        )

        # Aggregate metrics
        print(f"\n{SEPARATOR}")
        print("  Global AcquisitionMetrics (Scenario 5):")
        d = mgr5.metrics.to_dict()
        print(f"    Total runs       : {d['total_runs']}")
        print(f"    Total evidence   : {d['total_evidence']}")
        print(f"    Parallel eff.    : {d['parallel_efficiency']:.0%}")
        print(f"    Avg acq time     : {d['avg_acquisition_time_ms']:.3f} ms")
        if d.get("per_adapter"):
            print("    Per-adapter:")
            for name, info in sorted(d["per_adapter"].items()):
                print(
                    f"      {name:<20}  evidence={info['evidence']:<6}  "
                    f"avg={info['avg_latency_ms']:.2f}ms"
                )

    print(f"\n{'=' * 72}")
    print("  Benchmark complete.")
    print(f"{'=' * 72}\n")


if __name__ == "__main__":
    main()
