"""
scripts/phase9_bench.py
========================
Performance benchmark for CognitiveStrategyEngine.

Target: 1000 calls in < 3 seconds (median < 1ms, p95 < 3ms).

Usage:
    python scripts/phase9_bench.py
"""
import statistics
import time
from unittest.mock import MagicMock

from core.cognitive.engine import CognitiveStrategyEngine


def _mock_intent(intent, confidence=0.85):
    ir = MagicMock()
    ir.intent     = intent
    ir.confidence = confidence
    ir.entities   = []
    ir.method     = "rule"
    return ir


WORKLOAD = [
    ("open chrome",                            "browser.open",        0.95),
    ("explain recursion to me",                "knowledge.question",  0.85),
    ("compare NVIDIA and Gemini APIs",         "knowledge.question",  0.80),
    ("build a Python IDE from scratch",        "automation.workflow", 0.70),
    ("design an autonomous AI OS",             "automation.workflow", 0.65),
    ("it",                                     "unknown",             0.20),
    ("write a sorting algorithm",              "coding",              0.90),
    ("what did I do yesterday",                "memory.query",        0.85),
    ("describe my screen",                     "vision.describe",     0.90),
    ("search for machine learning tutorials",  "browser.search",      0.88),
]


def main() -> None:
    cse     = CognitiveStrategyEngine()
    n_calls = 1000
    latencies_ms: list[float] = []

    print(f"\nPhase 9 Benchmark — {n_calls} calls across {len(WORKLOAD)} workload items\n")

    t_total_start = time.perf_counter()

    for i in range(n_calls):
        text, intent, conf = WORKLOAD[i % len(WORKLOAD)]
        ir  = _mock_intent(intent, conf)
        t0  = time.perf_counter()
        cse.analyze(text, ir)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    total_s = time.perf_counter() - t_total_start

    median_ms = statistics.median(latencies_ms)
    p95_ms    = sorted(latencies_ms)[int(0.95 * n_calls)]
    p99_ms    = sorted(latencies_ms)[int(0.99 * n_calls)]
    min_ms    = min(latencies_ms)
    max_ms    = max(latencies_ms)

    print(f"  Total time  : {total_s:.3f}s  ({total_s*1000:.0f}ms)")
    print(f"  Median      : {median_ms:.3f}ms")
    print(f"  P95         : {p95_ms:.3f}ms")
    print(f"  P99         : {p99_ms:.3f}ms")
    print(f"  Min         : {min_ms:.3f}ms")
    print(f"  Max         : {max_ms:.3f}ms")

    print()
    m = cse.metrics
    print(f"  Escalations : {m.escalation_count}")
    print(f"  Clarifications : {m.clarification_requests}")
    print(f"  Avg confidence : {m.avg_confidence:.0%}")
    print()

    # ── Assertions ────────────────────────────────────────────────────────────
    passed = True
    if total_s >= 3.0:
        print(f"  FAIL  Total time {total_s:.2f}s ≥ 3.0s")
        passed = False
    else:
        print(f"  PASS  Total time {total_s:.3f}s < 3.0s")

    if median_ms >= 1.0:
        print(f"  WARN  Median {median_ms:.3f}ms ≥ 1.0ms (target < 1ms)")
    else:
        print(f"  PASS  Median {median_ms:.3f}ms < 1.0ms")

    if p95_ms >= 3.0:
        print(f"  WARN  P95 {p95_ms:.3f}ms ≥ 3.0ms (target < 3ms)")
    else:
        print(f"  PASS  P95 {p95_ms:.3f}ms < 3.0ms")

    print()
    if passed:
        print("  ✔ Benchmark PASSED\n")
    else:
        print("  ✘ Benchmark FAILED\n")
        import sys
        sys.exit(1)


if __name__ == "__main__":
    main()
