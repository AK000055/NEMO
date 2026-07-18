"""
scripts/phase10a_bench.py
==========================
Performance benchmark for Phase 10A Knowledge Core.

Targets
-------
  1000 KnowledgeRequest constructions  < 1 s
  1000 KnowledgePlanner runs           < 1 s
  1000 KnowledgeGraph builds           < 2 s
  1000 end-to-end acquire()            < 3 s
  Median latency                       < 2 ms
  P95 latency                          < 5 ms

Run
---
  python -m scripts.phase10a_bench
"""
from __future__ import annotations

import statistics
import sys
import time
from typing import Callable, List
from unittest.mock import MagicMock


# ── Runtime mock ──────────────────────────────────────────────────────────────

def _mock_runtime():
    runtime = MagicMock()
    mem = MagicMock()
    mem.list_memories.return_value = {
        "preferences": {"theme": "dark", "language": "Python"},
    }
    mem.get_preferences.return_value = {"theme": "dark"}
    mem.recent_searches.return_value = ["python", "fastapi"]
    mem.top_apps.return_value = [("VSCode", 10), ("Chrome", 5)]
    runtime.memory = mem
    ctx = MagicMock()
    ctx.build_planner_context.return_value = {"intent": "dev"}
    ctx.get_recent_actions.return_value = ["opened file", "ran tests"]
    runtime.context_engine = ctx
    return runtime


def _mock_intent(intent: str = "research"):
    ir = MagicMock()
    ir.intent = intent
    ir.confidence = 0.85
    return ir


# ── Benchmark runner ──────────────────────────────────────────────────────────

def bench(label: str, fn: Callable, n: int = 1000) -> List[float]:
    """Run fn n times and report timing."""
    latencies = []
    t_total = time.perf_counter()
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        latencies.append((time.perf_counter() - t0) * 1000)
    total_s = time.perf_counter() - t_total
    med  = statistics.median(latencies)
    p95  = sorted(latencies)[int(n * 0.95)]
    print(
        f"  {label:<40}  n={n}  total={total_s:.3f}s  "
        f"median={med:.2f}ms  p95={p95:.2f}ms"
    )
    return latencies


def check(label: str, latencies: List[float], total_s: float,
          max_total: float, max_median: float, max_p95: float) -> bool:
    n   = len(latencies)
    med = statistics.median(latencies)
    p95 = sorted(latencies)[int(n * 0.95)]
    ok  = total_s < max_total and med < max_median and p95 < max_p95
    status = "PASS" if ok else "FAIL"
    print(
        f"  [{status}] {label}: "
        f"total={total_s:.3f}s < {max_total}s  "
        f"median={med:.2f}ms < {max_median}ms  "
        f"p95={p95:.2f}ms < {max_p95}ms"
    )
    return ok


def main() -> int:
    print()
    print("=" * 72)
    print("  ORBIT Phase 10A — Knowledge Core Benchmark")
    print("=" * 72)
    print()

    results: List[bool] = []

    # ── 1. KnowledgeRequest construction ──────────────────────────────────
    from core.knowledge.request  import KnowledgeRequest
    from core.knowledge.defaults import KnowledgeSource

    def _make_request():
        KnowledgeRequest(
            request_id="abc123def456", goal="Compare NVIDIA and Gemini APIs",
            sub_questions=("What is NVIDIA?", "What is Gemini?"),
            required_sources=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
            optional_sources=(), max_sources=5,
            requires_recency=True, requires_multiple_sources=True,
            requires_citations=False, requires_conflict_detection=True,
            requires_validation=True,
        )

    t0 = time.perf_counter()
    lats = bench("KnowledgeRequest construction", _make_request, n=1000)
    t_total = time.perf_counter() - t0
    results.append(check("KnowledgeRequest ×1000", lats, t_total, 1.0, 2.0, 5.0))

    # ── 2. KnowledgePlanner ───────────────────────────────────────────────
    from core.knowledge.planner import KnowledgePlanner
    planner = KnowledgePlanner()
    goals = [
        "Compare NVIDIA and Gemini APIs",
        "How to build a FastAPI service",
        "Explain machine learning",
        "Build a REST API",
        "Analyse the performance of Redis",
    ]
    idx = [0]

    def _plan():
        planner.decompose(goals[idx[0] % len(goals)])
        idx[0] += 1

    t0 = time.perf_counter()
    lats = bench("KnowledgePlanner.decompose()", _plan, n=1000)
    t_total = time.perf_counter() - t0
    results.append(check("KnowledgePlanner ×1000", lats, t_total, 1.0, 2.0, 5.0))

    # ── 3. KnowledgeGraph build ───────────────────────────────────────────
    from core.knowledge.graph import KnowledgeGraph, KnowledgeNode, RelationshipType

    def _graph():
        g = KnowledgeGraph()
        n1 = KnowledgeNode(id=KnowledgeNode.make_id(), type="evidence",
                           content="test content", confidence=0.8)
        n2 = KnowledgeNode(id=KnowledgeNode.make_id(), type="claim",
                           content="test claim", confidence=0.7)
        g.add_node(n1)
        g.add_node(n2)
        g.add_edge(n2.id, RelationshipType.SUPPORTED_BY, n1.id)
        _ = g.snapshot()

    t0 = time.perf_counter()
    lats = bench("KnowledgeGraph build+snapshot", _graph, n=1000)
    t_total = time.perf_counter() - t0
    results.append(check("KnowledgeGraph ×1000", lats, t_total, 2.0, 2.0, 5.0))

    # ── 4. Full acquire() pipeline ────────────────────────────────────────
    from core.knowledge.engine import KnowledgeEngine
    ke      = KnowledgeEngine()
    runtime = _mock_runtime()
    intent  = _mock_intent()

    def _acquire():
        ke.acquire("Compare NVIDIA and Gemini APIs", intent, runtime=runtime)

    t0 = time.perf_counter()
    lats = bench("KnowledgeEngine.acquire() full pipeline", _acquire, n=1000)
    t_total = time.perf_counter() - t0
    results.append(check("acquire() ×1000", lats, t_total, 3.0, 2.0, 5.0))

    # ── Summary ───────────────────────────────────────────────────────────
    print()
    print("=" * 72)
    passed = sum(results)
    total  = len(results)
    print(f"  Results: {passed}/{total} benchmarks passed targets")
    print("=" * 72)
    print()

    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
