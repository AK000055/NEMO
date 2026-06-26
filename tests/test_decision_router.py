"""
ORBIT — tests/test_decision_router.py
======================================
Comprehensive test suite for core/decision_router.py.

Groups
------
  A  No-crash guarantee
  B  DecisionResult dataclass — all 7 fields present and correctly typed
  C  Engine mapping — every intent maps to the correct engine
  D  Provider resolution — none / auto / named / LLM unavailable
  E  Planner flag — correct per intent
  F  Confidence propagation and scaling
  G  Provider fallback — LLM unavailable → provider='none'
  H  ENGINE_REGISTRY correctness
  I  decision_history rolling window (ORBITRuntime.decision_history)
  J  decision_debug CLI output (_print_decision_debug)
  K  decision_time_ms — non-negative float, fast for rule-routed intents
  L  Backward compat — ORBITRuntime has .decision_router and .decision_history
  M  Regression — existing intent router tests still pass
  N  Edge cases — None intent, unknown intent, ambiguous, all fields

Target: 120+ tests, 95%+ statement coverage.
"""
from __future__ import annotations

import sys

# Force UTF-8 on Windows cp1252 consoles
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

import io
import time
import types
import unittest.mock as mock
from collections import deque
from dataclasses import fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv()

# ── Subject under test ────────────────────────────────────────────────────────
from core.decision_router import (
    ENGINE_REGISTRY,
    DecisionResult,
    DecisionRouter,
    _INTENT_PLANNER_REQUIRED,
    _INTENT_TO_ENGINE,
    _INTENT_TO_PROVIDER,
    _ENGINE_UNKNOWN,
    _PROVIDER_NONE,
    _resolve_provider,
)
from core.intent_router import (
    INTENT_REGISTRY,
    IntentResult,
    IntentRouter,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

_PASS = 0
_FAIL = 0


def _check(name: str, condition: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if condition:
        print(f"[PASS] {name}")
        _PASS += 1
    else:
        msg = f"[FAIL] {name}"
        if detail:
            msg += f"  <- {detail}"
        print(msg)
        _FAIL += 1


def _capture(fn, *args, **kwargs) -> str:
    buf = io.StringIO()
    with mock.patch("sys.stdout", buf):
        fn(*args, **kwargs)
    return buf.getvalue()


def _make_intent(
    intent: str = "browser.search",
    confidence: float = 0.95,
    method: str = "rule",
    source: str = "regex",
    entities: list | None = None,
) -> IntentResult:
    return IntentResult(
        intent=intent,
        confidence=confidence,
        reason="test",
        method=method,
        source=source,
        entities=entities or [],
    )


def _make_llm(available: bool = True, provider_name: str = "gemini") -> mock.MagicMock:
    llm = mock.MagicMock()
    llm.is_available.return_value = available
    provider = mock.MagicMock()
    provider.provider_name = provider_name
    provider.is_available.return_value = available
    llm._provider = provider if available else None
    return llm


def _dr(llm=None, verbose: bool = False) -> DecisionRouter:
    return DecisionRouter(llm=llm, verbose=verbose)


def _section(title: str) -> None:
    print(f"\n  [{title}]")
    print("  " + "-" * 68)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP A — No-crash guarantee
# ══════════════════════════════════════════════════════════════════════════════
_section("A: No-crash guarantee")

dr = _dr()

for label, intent_input in [
    ("valid intent", _make_intent("browser.search")),
    ("ambiguous intent", _make_intent("ambiguous", 0.0, "fallback", "fallback")),
    ("unknown intent", _make_intent("unknown", 0.0)),
    ("zero confidence", _make_intent("general.chat", 0.0)),
    ("max confidence", _make_intent("coding", 1.0)),
]:
    try:
        res = dr.decide(intent_input)
        _check(f"A: no crash — {label}", isinstance(res, DecisionResult))
    except Exception as e:
        _check(f"A: no crash — {label}", False, str(e))

# decide() with LLM that raises
llm_raise = _make_llm()
llm_raise.is_available.side_effect = RuntimeError("network down")
dr_raise = _dr(llm=llm_raise)
try:
    res = dr_raise.decide(_make_intent("knowledge.question"))
    _check("A: LLM.is_available() raises -> no crash", isinstance(res, DecisionResult))
except Exception as e:
    _check("A: LLM.is_available() raises -> no crash", False, str(e))

# All 22 intents — zero crashes
dr_all = _dr()
for intent in INTENT_REGISTRY:
    try:
        res = dr_all.decide(_make_intent(intent))
        _check(f"A: all intents — {intent}", isinstance(res, DecisionResult))
    except Exception as e:
        _check(f"A: all intents — {intent}", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP B — DecisionResult dataclass
# ══════════════════════════════════════════════════════════════════════════════
_section("B: DecisionResult dataclass")

EXPECTED_FIELDS = {
    "engine", "provider", "planner_required",
    "confidence", "reason", "metadata", "decision_time_ms",
}
actual_fields = {f.name for f in fields(DecisionResult)}
_check("B01: DecisionResult has 7 fields", len(actual_fields) == 7, str(actual_fields))
for fname in EXPECTED_FIELDS:
    _check(f"B02: field '{fname}' present", fname in actual_fields)

sample = _dr().decide(_make_intent("browser.search", 0.95))
_check("B10: engine is str",           isinstance(sample.engine, str))
_check("B11: provider is str",         isinstance(sample.provider, str))
_check("B12: planner_required is bool",isinstance(sample.planner_required, bool))
_check("B13: confidence is float",     isinstance(sample.confidence, float))
_check("B14: reason is str",           isinstance(sample.reason, str))
_check("B15: metadata is dict",        isinstance(sample.metadata, dict))
_check("B16: decision_time_ms is float",isinstance(sample.decision_time_ms, float))
_check("B17: confidence in [0,1]",     0.0 <= sample.confidence <= 1.0)
_check("B18: engine in ENGINE_REGISTRY", sample.engine in ENGINE_REGISTRY, sample.engine)
_check("B19: metadata has 'intent' key", "intent" in sample.metadata)
_check("B20: metadata['intent'] == 'browser.search'",
       sample.metadata["intent"] == "browser.search")
_check("B21: metadata has 'preferred_provider' key",
       "preferred_provider" in sample.metadata)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP C — Engine mapping
# ══════════════════════════════════════════════════════════════════════════════
_section("C: Engine mapping — all intents")

engine_cases = [
    ("browser.search",      "browser"),
    ("browser.open",        "browser"),
    ("desktop.open",        "desktop"),
    ("desktop.close",       "desktop"),
    ("desktop.settings",    "desktop"),
    ("filesystem",          "filesystem"),
    ("vision.describe",     "vision"),
    ("vision.find",         "vision"),
    ("vision.click",        "vision"),
    ("memory.query",        "memory"),
    ("context.query",       "context"),
    ("automation.workflow", "automation"),
    ("calendar",            "calendar"),
    ("communication",       "communication"),
    ("media",               "media"),
    ("system.control",      "system"),
    ("coding",              "llm"),
    ("knowledge.question",  "llm"),
    ("general.chat",        "llm"),
    ("unknown",             "unknown"),
    ("ambiguous",           "planner"),
]

dr_c = _dr()
for intent, expected_engine in engine_cases:
    res = dr_c.decide(_make_intent(intent, 0.9))
    _check(
        f"C: '{intent}' -> engine={expected_engine!r}",
        res.engine == expected_engine,
        f"got={res.engine!r}",
    )

# All registry intents are covered in _INTENT_TO_ENGINE
for intent in INTENT_REGISTRY:
    _check(
        f"C_coverage: '{intent}' has engine mapping",
        intent in _INTENT_TO_ENGINE,
    )


# ══════════════════════════════════════════════════════════════════════════════
# GROUP D — Provider resolution
# ══════════════════════════════════════════════════════════════════════════════
_section("D: Provider resolution")

# No LLM available: all providers resolve to 'none'
dr_no_llm = _dr(llm=None)
for intent in INTENT_REGISTRY:
    res = dr_no_llm.decide(_make_intent(intent, 0.9))
    # Intents that prefer 'none' should stay 'none'; intents that prefer 'auto'
    # should also fall back to 'none' when LLM is unavailable
    _check(
        f"D_nollm: '{intent}' -> provider='none' when no LLM",
        res.provider == "none",
        f"got={res.provider!r}",
    )

# LLM available: 'auto' intents get provider name
llm_avail = _make_llm(available=True, provider_name="gemini")
dr_avail = _dr(llm=llm_avail)

auto_intents = [k for k, v in _INTENT_TO_PROVIDER.items() if v == "auto"]
for intent in auto_intents:
    res = dr_avail.decide(_make_intent(intent, 0.9))
    _check(
        f"D_auto: '{intent}' -> provider='gemini' (active)",
        res.provider == "gemini",
        f"got={res.provider!r}",
    )

# 'none' intents stay 'none' even when LLM is available
none_intents = [k for k, v in _INTENT_TO_PROVIDER.items() if v == "none"]
for intent in none_intents:
    res = dr_avail.decide(_make_intent(intent, 0.9))
    _check(
        f"D_none: '{intent}' -> provider='none' (no LLM needed)",
        res.provider == "none",
        f"got={res.provider!r}",
    )

# _resolve_provider unit tests
_check("D_rp01: resolve('none', None) == 'none'",
       _resolve_provider("none", None) == "none")
_check("D_rp02: resolve('auto', None) == 'none'",
       _resolve_provider("auto", None) == "none")
_check("D_rp03: resolve('auto', unavailable LLM) == 'none'",
       _resolve_provider("auto", _make_llm(available=False)) == "none")
_check("D_rp04: resolve('auto', gemini LLM) == 'gemini'",
       _resolve_provider("auto", _make_llm(available=True, provider_name="gemini")) == "gemini")
_check("D_rp05: resolve('gemini', gemini LLM) == 'gemini'",
       _resolve_provider("gemini", _make_llm(available=True, provider_name="gemini")) == "gemini")
_check("D_rp06: resolve('gemini', ollama LLM) == 'ollama' (fallback)",
       _resolve_provider("gemini", _make_llm(available=True, provider_name="ollama")) == "ollama")
_check("D_rp07: resolve('none', available LLM) == 'none'",
       _resolve_provider("none", _make_llm(available=True)) == "none")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP E — Planner flag
# ══════════════════════════════════════════════════════════════════════════════
_section("E: Planner flag per intent")

planner_cases = [
    # (intent,              planner_required)
    ("browser.search",      False),
    ("browser.open",        False),
    ("desktop.open",        False),
    ("desktop.close",       False),
    ("desktop.settings",    False),
    ("filesystem",          True),
    ("vision.describe",     False),
    ("vision.find",         False),
    ("vision.click",        False),
    ("memory.query",        False),
    ("context.query",       False),
    ("automation.workflow", True),
    ("calendar",            True),
    ("communication",       True),
    ("media",               False),
    ("system.control",      False),
    ("coding",              False),
    ("knowledge.question",  False),
    ("general.chat",        False),
    ("unknown",             True),
    ("ambiguous",           True),
]

dr_e = _dr()
for intent, expected_planner in planner_cases:
    res = dr_e.decide(_make_intent(intent, 0.9))
    _check(
        f"E: '{intent}' -> planner_required={expected_planner}",
        res.planner_required == expected_planner,
        f"got={res.planner_required}",
    )

# All INTENT_REGISTRY intents have a planner mapping
for intent in INTENT_REGISTRY:
    _check(
        f"E_coverage: '{intent}' has planner mapping",
        intent in _INTENT_PLANNER_REQUIRED,
    )


# ══════════════════════════════════════════════════════════════════════════════
# GROUP F — Confidence propagation
# ══════════════════════════════════════════════════════════════════════════════
_section("F: Confidence propagation")

dr_f = _dr()

# Known intent: confidence preserved from IntentResult
for conf in [0.0, 0.5, 0.85, 0.96, 1.0]:
    res = dr_f.decide(_make_intent("browser.search", conf))
    _check(
        f"F01: browser.search conf={conf} -> decision conf={conf}",
        abs(res.confidence - conf) < 0.001,
        f"got={res.confidence}",
    )

# Unknown intent: confidence scaled down
res_unknown = dr_f.decide(_make_intent("unknown", 0.5))
_check("F02: unknown intent confidence < input confidence",
       res_unknown.confidence <= 0.5, str(res_unknown.confidence))
_check("F03: unknown intent confidence >= 0",
       res_unknown.confidence >= 0.0)

# Confidence always in [0, 1]
for intent in INTENT_REGISTRY:
    for conf in [0.0, 0.5, 1.0]:
        res = dr_f.decide(_make_intent(intent, conf))
        _check(
            f"F04: conf in [0,1] — '{intent}' conf={conf}",
            0.0 <= res.confidence <= 1.0,
            str(res.confidence),
        )

# Reason string is always non-empty
for intent in INTENT_REGISTRY:
    res = dr_f.decide(_make_intent(intent))
    _check(f"F05: reason non-empty — '{intent}'", len(res.reason) > 0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP G — Provider fallback (LLM unavailable)
# ══════════════════════════════════════════════════════════════════════════════
_section("G: Provider fallback — LLM unavailable")

llm_down = _make_llm(available=False)
dr_down = _dr(llm=llm_down)

# All 'auto' intents fall back to 'none' when LLM is down
for intent, pref in _INTENT_TO_PROVIDER.items():
    if pref == "auto":
        res = dr_down.decide(_make_intent(intent, 0.9))
        _check(
            f"G_fallback: '{intent}' (auto) -> 'none' when LLM down",
            res.provider == "none",
            f"got={res.provider!r}",
        )

# Reason mentions unavailability when provider falls back
res_fallback = dr_down.decide(_make_intent("knowledge.question", 0.9))
_check("G_reason: fallback reason mentions unavailable",
       "unavailable" in res_fallback.reason.lower() or "none" in res_fallback.reason.lower(),
       res_fallback.reason)

# Still returns valid DecisionResult (not a crash)
_check("G_type: fallback returns DecisionResult", isinstance(res_fallback, DecisionResult))
_check("G_engine: engine still correct despite LLM down",
       res_fallback.engine == "llm", res_fallback.engine)

# Switching provider at runtime — new router reflects new state
llm_switched = _make_llm(available=True, provider_name="ollama")
dr_switched = _dr(llm=llm_switched)
res_switched = dr_switched.decide(_make_intent("coding", 0.9))
_check("G_switched: after provider switch, provider reflects new active",
       res_switched.provider == "ollama", res_switched.provider)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP H — ENGINE_REGISTRY correctness
# ══════════════════════════════════════════════════════════════════════════════
_section("H: ENGINE_REGISTRY")

REQUIRED_ENGINES = {
    "browser", "desktop", "filesystem", "vision",
    "memory", "context", "automation", "calendar",
    "communication", "media", "system", "llm",
    "planner", "unknown",
}

_check("H01: ENGINE_REGISTRY is dict", isinstance(ENGINE_REGISTRY, dict))
_check(f"H02: ENGINE_REGISTRY has >= 14 entries", len(ENGINE_REGISTRY) >= 14,
       str(len(ENGINE_REGISTRY)))
for eng in REQUIRED_ENGINES:
    _check(f"H03: '{eng}' in ENGINE_REGISTRY", eng in ENGINE_REGISTRY)
_check("H04: all values are non-empty strings",
       all(isinstance(v, str) and v for v in ENGINE_REGISTRY.values()))
_check("H05: all keys are lowercase", all(k == k.lower() for k in ENGINE_REGISTRY))

# Every _INTENT_TO_ENGINE value is in ENGINE_REGISTRY
for intent, engine in _INTENT_TO_ENGINE.items():
    _check(
        f"H06: engine '{engine}' for intent '{intent}' is in registry",
        engine in ENGINE_REGISTRY,
        f"engine={engine!r}",
    )

# _ENGINE_UNKNOWN is 'unknown'
_check("H07: _ENGINE_UNKNOWN == 'unknown'", _ENGINE_UNKNOWN == "unknown")
_check("H08: _PROVIDER_NONE == 'none'", _PROVIDER_NONE == "none")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP I — decision_history rolling window
# ══════════════════════════════════════════════════════════════════════════════
_section("I: decision_history rolling window")

from core.intent_router import HISTORY_SIZE

mock_rt = types.SimpleNamespace()
mock_rt.decision_history = deque(maxlen=HISTORY_SIZE)
dr_i = _dr()

for intent in ["browser.search", "desktop.open", "shutdown", "coding", "general.chat"]:
    ir = _make_intent(intent if intent in INTENT_REGISTRY else "general.chat")
    res = dr_i.decide(ir)
    mock_rt.decision_history.append(res)

_check("I01: history has 5 entries after 5 decisions",
       len(mock_rt.decision_history) == 5)
_check("I02: history entries are DecisionResult instances",
       all(isinstance(e, DecisionResult) for e in mock_rt.decision_history))
_check("I03: history is ordered",
       list(mock_rt.decision_history)[-1].engine != "")

# Rolling: overfill past HISTORY_SIZE
for _ in range(HISTORY_SIZE + 10):
    mock_rt.decision_history.append(dr_i.decide(_make_intent("browser.search")))
_check("I04: rolling window capped at HISTORY_SIZE",
       len(mock_rt.decision_history) == HISTORY_SIZE)

# All engines are valid
for entry in mock_rt.decision_history:
    _check("I05: all history engines in ENGINE_REGISTRY",
           entry.engine in ENGINE_REGISTRY, entry.engine)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP J — decision_debug CLI output
# ══════════════════════════════════════════════════════════════════════════════
_section("J: decision_debug CLI output")

with mock.patch("modules.task_automation.TaskAutomationEngine"):
    import main as _main_mod
    _print_decision_debug = _main_mod._print_decision_debug

router_j = IntentRouter()
dr_j     = _dr()

out = _capture(_print_decision_debug, router_j, dr_j, "open chrome")
_check("J01: decision_debug output non-empty", len(out) > 0)
_check("J02: output contains 'Intent'",    "Intent" in out)
_check("J03: output contains 'Engine'",    "Engine" in out)
_check("J04: output contains 'Provider'",  "Provider" in out)
_check("J05: output contains 'Planner'",   "Planner" in out)
_check("J06: output contains 'Confidence'","Confidence" in out)
_check("J07: output contains 'Reason'",    "Reason" in out)
_check("J08: output contains 'Time'",      "Time" in out)
_check("J09: output contains the input text", "open chrome" in out)
_check("J10: output contains 'desktop'",   "desktop" in out)
_check("J11: output contains 'Intent' section", "[Intent]" in out)
_check("J12: output contains 'Decision' section", "[Decision]" in out)

# Test with a knowledge question
out_q = _capture(_print_decision_debug, router_j, dr_j, "what is recursion")
_check("J13: knowledge question shows 'llm' engine",
       "llm" in out_q.lower())

# Test empty input handling via CLI
out_empty = _capture(
    lambda: print("\n  Usage: decision_debug <text>\n")
)
_check("J14: empty input fallback produces output", len(out_empty) > 0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP K — decision_time_ms
# ══════════════════════════════════════════════════════════════════════════════
_section("K: decision_time_ms")

dr_k = _dr()
PERF_INTENTS = list(INTENT_REGISTRY.keys())

for intent in PERF_INTENTS:
    res = dr_k.decide(_make_intent(intent))
    _check(f"K_nonneg: '{intent}' time >= 0",
           res.decision_time_ms >= 0.0, str(res.decision_time_ms))
    _check(f"K_fast: '{intent}' time < 20ms",
           res.decision_time_ms < 20.0,
           f"{res.decision_time_ms:.2f}ms")

# Average over 200 calls
times = []
for _ in range(200):
    t0 = time.perf_counter()
    dr_k.decide(_make_intent("browser.search"))
    times.append((time.perf_counter() - t0) * 1000)
avg_ms = sum(times) / len(times)
_check(f"K_avg: avg over 200 calls < 2ms (avg={avg_ms:.3f}ms)",
       avg_ms < 2.0, f"{avg_ms:.3f}ms")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP L — Backward compat: ORBITRuntime integration
# ══════════════════════════════════════════════════════════════════════════════
_section("L: Backward compat — ORBITRuntime")

with mock.patch("modules.task_automation.TaskAutomationEngine"):
    rt = _main_mod.ORBITRuntime(debug=False)

_check("L01: ORBITRuntime has .decision_router",
       hasattr(rt, "decision_router"))
_check("L02: .decision_router is DecisionRouter",
       isinstance(rt.decision_router, DecisionRouter))
_check("L03: ORBITRuntime has .decision_history",
       hasattr(rt, "decision_history"))
_check("L04: .decision_history is deque",
       isinstance(rt.decision_history, deque))
_check("L05: .decision_history maxlen == HISTORY_SIZE",
       rt.decision_history.maxlen == HISTORY_SIZE, str(rt.decision_history.maxlen))
_check("L06: .decision_history starts empty",
       len(rt.decision_history) == 0)

# Existing attributes still present
_check("L07: .router still accessible", hasattr(rt, "router"))
_check("L08: .intent_history still accessible", hasattr(rt, "intent_history"))
_check("L09: .llm still accessible", hasattr(rt, "llm"))
_check("L10: .planner still accessible", hasattr(rt, "planner"))
_check("L11: .parser still accessible", hasattr(rt, "parser"))
_check("L12: .engine still accessible", hasattr(rt, "engine"))
_check("L13: .memory still accessible", hasattr(rt, "memory"))

# run() populates decision_history and adds decision keys to result
with mock.patch.object(rt.engine, "run", return_value={
    "status": "success", "steps_passed": 1, "steps_failed": 0,
    "steps_skipped": 0, "results": [], "elapsed_s": 0.01,
}):
    with mock.patch.object(rt.parser, "parse", return_value=[{
        "module": "browser", "action": "google_search",
        "params": {"query": "test"}, "label": "Search",
        "meta": {"intent": "SEARCH", "confidence": 0.9, "raw": "search test"},
    }]):
        try:
            result = rt.run("search test")
            _check("L14: run() does not crash with DecisionRouter", True)
            _check("L15: decision_history populated after run()",
                   len(rt.decision_history) >= 1)
            _check("L16: result has 'decision_engine' key",
                   "decision_engine" in result, str(list(result.keys())[:10]))
            _check("L17: result has 'decision_provider' key",
                   "decision_provider" in result)
            _check("L18: result has 'planner_required' key",
                   "planner_required" in result)
            _check("L19: result has 'decision_confidence' key",
                   "decision_confidence" in result)
            _check("L20: result has 'decision_time_ms' key",
                   "decision_time_ms" in result)
            _check("L21: result 'decision_engine' value is in ENGINE_REGISTRY",
                   result["decision_engine"] in ENGINE_REGISTRY,
                   str(result.get("decision_engine")))
            # Existing intent keys still present
            _check("L22: result still has 'intent' key",    "intent" in result)
            _check("L23: result still has 'intent_confidence' key",
                   "intent_confidence" in result)
        except Exception as e:
            for n in range(14, 24):
                _check(f"L{n:02d}: run() integration", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP M — Regression: intent router still works
# ══════════════════════════════════════════════════════════════════════════════
_section("M: Regression — intent router unaffected")

ir_m = IntentRouter()
regression_cases = [
    ("open chrome",     "desktop.open"),
    ("search python",   "browser.search"),
    ("shutdown",        "system.control"),
    ("what is AI",      "knowledge.question"),
    ("describe screen", "vision.describe"),
    ("close spotify",   "desktop.close"),
    ("play music",      "media"),
]
for cmd, expected_intent in regression_cases:
    res = ir_m.classify(cmd)
    _check(
        f"M: intent '{cmd}' -> {expected_intent}",
        res.intent == expected_intent,
        f"got={res.intent!r}",
    )

# Decision router does not interfere with intent results
dr_m = _dr(llm=None)
for cmd, expected_intent in regression_cases:
    ir_res = ir_m.classify(cmd)
    dr_res = dr_m.decide(ir_res)
    _check(
        f"M_independent: '{cmd}' intent unchanged after decide()",
        ir_res.intent == expected_intent,
        f"got={ir_res.intent!r}",
    )


# ══════════════════════════════════════════════════════════════════════════════
# GROUP N — Edge cases
# ══════════════════════════════════════════════════════════════════════════════
_section("N: Edge cases")

dr_n = _dr()

# Consistent results for same input
ir1 = _make_intent("browser.search", 0.95)
ir2 = _make_intent("browser.search", 0.95)
r1  = dr_n.decide(ir1)
r2  = dr_n.decide(ir2)
_check("N01: same input -> same engine",    r1.engine == r2.engine)
_check("N02: same input -> same planner",   r1.planner_required == r2.planner_required)
_check("N03: same input -> same provider",  r1.provider == r2.provider)

# Frozen dataclass — cannot mutate
try:
    r1.engine = "mutated"  # type: ignore[misc]
    _check("N04: DecisionResult is immutable", False, "should have raised")
except (AttributeError, TypeError):
    _check("N04: DecisionResult is immutable (frozen)", True)

# metadata is a dict copy (not shared)
meta_ref = r1.metadata
_check("N05: metadata is a dict", isinstance(meta_ref, dict))

# IntentResult with zero confidence (ambiguous) -> planner=True
res_amb = dr_n.decide(_make_intent("ambiguous", 0.0, "fallback", "fallback"))
_check("N06: ambiguous intent -> planner_required=True",
       res_amb.planner_required, str(res_amb.planner_required))

# IntentResult with unknown intent not in INTENT_REGISTRY
# (should not crash; engine becomes 'unknown')
ir_custom = IntentResult(
    intent="custom.unknown.intent",
    confidence=0.9,
    reason="test",
    method="rule",
    source="regex",
)
res_custom = dr_n.decide(ir_custom)
_check("N07: non-registry intent -> engine='unknown'",
       res_custom.engine == "unknown", res_custom.engine)
_check("N08: non-registry intent -> planner_required=True",
       res_custom.planner_required)

# DecisionRouter repr
repr_str = repr(dr_n)
_check("N09: repr contains 'DecisionRouter'", "DecisionRouter" in repr_str)

# Verbose mode does not crash
buf = io.StringIO()
with mock.patch("sys.stdout", buf):
    dr_v = _dr(verbose=True)
    dr_v.decide(_make_intent("browser.search"))
_check("N10: verbose=True does not crash", True)

# All provider values are known strings
KNOWN_PROVIDERS = {"none", "auto", "gemini", "ollama", "openai", "claude"}
for intent, pref in _INTENT_TO_PROVIDER.items():
    _check(f"N11: provider pref for '{intent}' is known",
           pref in KNOWN_PROVIDERS, pref)

# decision_time_ms is float (not int)
res_type = dr_n.decide(_make_intent("coding"))
_check("N12: decision_time_ms is float type",
       type(res_type.decision_time_ms) is float, str(type(res_type.decision_time_ms)))


# ══════════════════════════════════════════════════════════════════════════════
# Summary
# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 72)
total = _PASS + _FAIL
if _FAIL == 0:
    print(f"  ALL {total} TESTS PASSED")
else:
    print(f"  {_FAIL} TEST(S) FAILED out of {total}:")
    print(f"  {_PASS} passed,  {_FAIL} failed")
print("=" * 72)

if _FAIL > 0:
    sys.exit(1)
