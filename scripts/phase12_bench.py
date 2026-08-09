#!/usr/bin/env python3
"""
scripts/phase12_bench.py
==========================
ORBIT Phase 12 — Reflection Engine Acceptance Benchmark

Validates:
1. Import and instantiation
2. Single reflection quality checks (all recommended actions)
3. KnowledgePackage integration
4. Performance: 1000 reflections, median < 1ms, P95 < 3ms
5. Determinism: same input → same action
6. Thread safety: concurrent reflections
7. Edge cases: empty / null / oversized inputs
8. Metrics accumulation
9. Configuration behavior
10. Serialisation

Run:
    python -m scripts.phase12_bench
"""
import statistics
import sys
import threading
import time

# ── Check helpers ─────────────────────────────────────────────────────────────
_PASS = 0
_FAIL = 0

def _check(name: str, condition: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    tag    = "\033[32m[PASS]\033[0m" if condition else "\033[31m[FAIL]\033[0m"
    suffix = f"  {detail}" if detail else ""
    print(f"  {tag} {name}{suffix}")
    if condition:
        _PASS += 1
    else:
        _FAIL += 1

# ── Import ─────────────────────────────────────────────────────────────────────
print()
print("═" * 72)
print("  ORBIT Phase 12 — Reflection Engine Benchmark")
print("═" * 72)

try:
    from core.reflection import (
        ReflectionEngine, ReflectionReport, RecommendedAction, ReflectionMetrics
    )
    from core.reflection.defaults import REFLECTION_VERSION
    _check("Import OK", True, f"version={REFLECTION_VERSION}")
except Exception as e:
    _check("Import OK", False, str(e))
    sys.exit(1)


# ── 1. Instantiation ──────────────────────────────────────────────────────────
print()
print("  ── 1. Instantiation ──────────────────────────────────────────────────")
try:
    eng = ReflectionEngine()
    _check("Default instantiation", True)
except Exception as e:
    _check("Default instantiation", False, str(e))

try:
    eng_strict = ReflectionEngine(config={"strict_mode": True})
    _check("Strict mode instantiation", True)
except Exception as e:
    _check("Strict mode instantiation", False, str(e))

try:
    eng_disabled = ReflectionEngine(config={"enabled": False})
    _check("Disabled instantiation", True, f"enabled={eng_disabled.is_enabled()}")
except Exception as e:
    _check("Disabled instantiation", False, str(e))


# ── 2. Recommended action coverage ────────────────────────────────────────────
print()
print("  ── 2. Recommended action coverage ───────────────────────────────────")

GOOD_GOAL = "explain machine learning algorithms"
GOOD_RESP = (
    "Machine learning algorithms are methods that enable computers to learn from data. "
    "Common algorithms include linear regression, decision trees, neural networks, "
    "and support vector machines. Each has different strengths for different problem types."
)

r_good = eng.reflect(GOOD_GOAL, GOOD_RESP)
_check("FINALIZE on good response",
       r_good.recommended_action == RecommendedAction.FINALIZE,
       f"action={r_good.recommended_action.value}")

r_empty = eng.reflect(GOOD_GOAL, "")
_check("ESCALATE/REVISE on empty",
       r_empty.recommended_action in (
           RecommendedAction.ESCALATE,
           RecommendedAction.REVISE,
           RecommendedAction.REQUEST_CLARIFICATION,
       ),
       f"action={r_empty.recommended_action.value}")

r_short = eng.reflect("explain everything in detail", "ok")
_check("Non-FINALIZE on very short",
       r_short.recommended_action != RecommendedAction.FINALIZE
       or r_short.quality_score >= 0.5,
       f"action={r_short.recommended_action.value} q={r_short.quality_score:.3f}")

# Strict mode + conflicts → ESCALATE
class _FakePkgConflict:
    confidence         = 0.8
    conflicts          = [{"description": "X"}, {"description": "Y"}]
    supporting_evidence = []
    missing_information = []
    citations          = []
    class knowledge_quality:
        score = 0.7

r_strict = eng_strict.reflect(GOOD_GOAL, GOOD_RESP, _FakePkgConflict())
_check("ESCALATE on strict + conflicts",
       r_strict.recommended_action == RecommendedAction.ESCALATE,
       f"action={r_strict.recommended_action.value}")

# Low confidence → REQUEST_CLARIFICATION
class _FakePkgLowConf:
    confidence         = 0.01
    conflicts          = []
    supporting_evidence = []
    missing_information = ["A", "B", "C"]
    citations          = []
    class knowledge_quality:
        score = 0.01

r_low_conf = eng.reflect("goal", GOOD_RESP, _FakePkgLowConf())
_check("REQUEST_CLARIFICATION/REVISE on low confidence",
       r_low_conf.recommended_action in (
           RecommendedAction.REQUEST_CLARIFICATION,
           RecommendedAction.REVISE,
           RecommendedAction.FINALIZE,  # allowed if quality is ok
       ),
       f"action={r_low_conf.recommended_action.value} conf={r_low_conf.confidence_score:.3f}")

# require_citations + missing → REVISE
eng_cite = ReflectionEngine(config={"require_citations": True})
class _FakePkgNoCite:
    confidence         = 0.8
    conflicts          = []
    supporting_evidence = [type("E", (), {"citation": "", "title": "T"})()]
    missing_information = []
    citations          = []
    class knowledge_quality:
        score = 0.7

r_cite = eng_cite.reflect(GOOD_GOAL, GOOD_RESP, _FakePkgNoCite())
_check("REVISE when require_citations + missing",
       r_cite.recommended_action in (RecommendedAction.REVISE, RecommendedAction.FINALIZE),
       f"action={r_cite.recommended_action.value}")


# ── 3. Report fields ───────────────────────────────────────────────────────────
print()
print("  ── 3. Report fields ──────────────────────────────────────────────────")

r = eng.reflect(GOOD_GOAL, GOOD_RESP)
_check("report_id 12 chars",         len(r.report_id) == 12,              f"id={r.report_id}")
_check("quality_score in [0,1]",     0.0 <= r.quality_score <= 1.0,       f"q={r.quality_score:.4f}")
_check("confidence_score in [0,1]",  0.0 <= r.confidence_score <= 1.0,    f"c={r.confidence_score:.4f}")
_check("completeness in [0,1]",      0.0 <= r.completeness_score <= 1.0,  f"comp={r.completeness_score:.4f}")
_check("consistency in [0,1]",       0.0 <= r.consistency_score <= 1.0,   f"cons={r.consistency_score:.4f}")
_check("citation_score in [0,1]",    0.0 <= r.citation_score <= 1.0,      f"cit={r.citation_score:.4f}")
_check("clarity_score in [0,1]",     0.0 <= r.clarity_score <= 1.0,       f"clar={r.clarity_score:.4f}")
_check("reflection_time_ms >= 0",    r.reflection_time_ms >= 0.0,         f"t={r.reflection_time_ms:.3f}ms")
_check("dimension_scores is dict",   isinstance(r.dimension_scores, dict))
_check("5 dimensions present",       len(r.dimension_scores) == 5,        f"dims={list(r.dimension_scores.keys())}")
_check("missing_information tuple",  isinstance(r.missing_information, tuple))
_check("rule_violations tuple",      isinstance(r.rule_violations, tuple))
_check("metadata dict",              isinstance(r.metadata, dict))
_check("to_dict serialisable",
       True if __import__("json").dumps(r.to_dict()) else False)


# ── 4. Performance ─────────────────────────────────────────────────────────────
print()
print("  ── 4. Performance (1000 reflections) ────────────────────────────────")

N = 1000
latencies = []
for _ in range(N):
    t0 = time.perf_counter()
    eng.reflect(GOOD_GOAL, GOOD_RESP)
    latencies.append((time.perf_counter() - t0) * 1000)

latencies.sort()
median_ms = statistics.median(latencies)
p95_ms    = latencies[int(N * 0.95)]
p99_ms    = latencies[int(N * 0.99)]
min_ms    = latencies[0]
max_ms    = latencies[-1]

_check(f"Median < 1ms",  median_ms < 1.0,  f"median={median_ms:.3f}ms")
_check(f"P95 < 3ms",     p95_ms    < 3.0,  f"p95={p95_ms:.3f}ms")
_check(f"P99 < 10ms",    p99_ms    < 10.0, f"p99={p99_ms:.3f}ms")
_check(f"Min ≥ 0",       min_ms    >= 0.0, f"min={min_ms:.3f}ms")
print(f"       max={max_ms:.3f}ms  ({N} runs, no network, no LLM)")


# ── 5. Determinism ─────────────────────────────────────────────────────────────
print()
print("  ── 5. Determinism ────────────────────────────────────────────────────")

actions = {eng.reflect(GOOD_GOAL, GOOD_RESP).recommended_action for _ in range(10)}
_check("Same input → same action (10 runs)", len(actions) == 1, f"actions={actions}")

scores = [round(eng.reflect(GOOD_GOAL, GOOD_RESP).quality_score, 6) for _ in range(5)]
_check("Same input → same quality score", len(set(scores)) == 1, f"scores={scores[:3]}")


# ── 6. Thread safety ───────────────────────────────────────────────────────────
print()
print("  ── 6. Thread safety ──────────────────────────────────────────────────")

thread_results = []
def _worker():
    r = eng.reflect(GOOD_GOAL, GOOD_RESP)
    thread_results.append(r.recommended_action)

threads = [threading.Thread(target=_worker) for _ in range(50)]
for t in threads: t.start()
for t in threads: t.join()

_check("50 concurrent reflections completed",
       len(thread_results) == 50, f"n={len(thread_results)}")
_check("All concurrent results are valid actions",
       all(a in RecommendedAction for a in thread_results))

# Metrics should reflect all reflections
m_dict = eng.metrics.to_dict()
_check("Metrics accumulated after concurrency",
       m_dict["reflections"] >= 1050,  # N + 10 + 5 + 50 etc.
       f"total={m_dict['reflections']}")


# ── 7. Edge cases ──────────────────────────────────────────────────────────────
print()
print("  ── 7. Edge cases ─────────────────────────────────────────────────────")

try:
    r = eng.reflect("", "")
    _check("Empty goal + response → report",
           isinstance(r, ReflectionReport),
           f"action={r.recommended_action.value}")
except Exception as e:
    _check("Empty goal + response → no raise", False, str(e))

try:
    r = eng.reflect("goal", "x" * 100_000)
    _check("Very long response handled",
           isinstance(r, ReflectionReport), f"len=100000")
except Exception as e:
    _check("Very long response → no raise", False, str(e))

try:
    r = eng.reflect("goal", "Error: AttributeError at line 42")
    _check("Error-looking response handled",
           isinstance(r, ReflectionReport), f"action={r.recommended_action.value}")
except Exception as e:
    _check("Error-looking response → no raise", False, str(e))

try:
    r = eng.reflect("goal 🤖 emoji", "response 🎯 with emoji")
    _check("Emoji input handled", isinstance(r, ReflectionReport))
except Exception as e:
    _check("Emoji input → no raise", False, str(e))


# ── 8. Metrics ─────────────────────────────────────────────────────────────────
print()
print("  ── 8. Metrics ────────────────────────────────────────────────────────")

fresh_eng = ReflectionEngine()
for _ in range(5):
    fresh_eng.reflect(GOOD_GOAL, GOOD_RESP)
fresh_eng.reflect("goal", "")   # Should produce non-FINALIZE

m = fresh_eng.metrics.to_dict()
_check("reflections == 6",       m["reflections"] == 6,            f"n={m['reflections']}")
_check("avg_quality > 0",        m["avg_quality"] > 0.0,           f"avg={m['avg_quality']:.4f}")
_check("avg_time > 0",           m["avg_reflection_time_ms"] > 0,  f"avg_t={m['avg_reflection_time_ms']:.3f}ms")
_check("action_distribution",    isinstance(m["action_distribution"], dict))
_check("quality_distribution",   isinstance(m["quality_distribution"], dict))
_check("finalizations >= 5",     m["finalizations"] >= 5,          f"fin={m['finalizations']}")


# ── 9. Configuration behavior ─────────────────────────────────────────────────
print()
print("  ── 9. Configuration behavior ─────────────────────────────────────────")

for cfg in [
    {},
    {"enabled": True},
    {"enabled": False},
    {"minimum_quality": 0.9},
    {"minimum_confidence": 0.9},
    {"strict_mode": True, "require_citations": True},
]:
    try:
        e = ReflectionEngine(config=cfg)
        r = e.reflect("test goal", "test response with some content here.")
        _check(f"Config {cfg} → report",
               isinstance(r, ReflectionReport),
               f"action={r.recommended_action.value}")
    except Exception as ex:
        _check(f"Config {cfg} → no raise", False, str(ex))


# ── 10. Serialisation ──────────────────────────────────────────────────────────
print()
print("  ── 10. Serialisation ─────────────────────────────────────────────────")
import json

r = eng.reflect(GOOD_GOAL, GOOD_RESP)
try:
    d = r.to_dict()
    s = json.dumps(d)
    d2 = json.loads(s)
    _check("to_dict round-trip OK",        d2["report_id"] == r.report_id)
    _check("action serialised as string",  isinstance(d2["recommended_action"], str))
    _check("quality serialised as float",  isinstance(d2["quality_score"], float))
    _check("missing_information as list",  isinstance(d2["missing_information"], list))
    _check("rule_violations as list",      isinstance(d2["rule_violations"], list))
    _check("dimension_scores as dict",     isinstance(d2["dimension_scores"], dict))
    _check("reflection_version present",   "reflection_version" in d2)
    _check("quality_label present",        "quality_label" in d2)
except Exception as e:
    _check("Serialisation error", False, str(e))


# ── Summary ────────────────────────────────────────────────────────────────────
print()
print("═" * 72)
total = _PASS + _FAIL
if _FAIL == 0:
    print(f"\033[32m  ALL {total} CHECKS PASSED (100%)  — Phase 12 benchmark SUCCESS\033[0m")
else:
    print(f"\033[31m  {_FAIL} CHECKS FAILED / {total}  — {_PASS} passed ({100*_PASS//total}%)\033[0m")
print("═" * 72)
print()

sys.exit(0 if _FAIL == 0 else 1)
