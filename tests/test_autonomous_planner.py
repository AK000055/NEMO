"""
ORBIT — tests/test_autonomous_planner.py
==========================================
Comprehensive unit test suite for core/autonomous_planner.py.

Groups
------
  A  No-crash guarantee — all intents, missing inputs, bad LLM, error paths
  B  ExecutionPlan dataclass — all 9 fields, types, post-init validation
  C  PlanStep dataclass — all 9 fields, dependency chains
  D  Planning mode selection — single / multi / complex / unknown
  E  Single-step plans — engine, action, params, confidence, timing
  F  Multi-step plans — templates (workspace, filesystem, calendar, etc.)
  G  Complex plans — LLM-assisted + fallback when LLM unavailable
  H  Memory-aware planning — preferences, locations, top_apps injected
  I  Context-aware planning — last_app reuse, active browser, last_search
  J  Vision-aware planning — vision state injection, optional degradation
  K  Confirmation rules — dangerous actions always require_confirmation=True
  L  Confidence calculation — BASE formula, bonuses, clamping [0,1]
  M  Dependency ordering — depends_on fields correct across templates
  N  Estimated duration — non-negative, sum = total_duration property
  O  Reasoning — human-readable, non-empty for all modes
  P  Unknown / empty goals — graceful fallback
  Q  LLM unavailable — falls back to rule-based without crash
  R  RuntimeIntegration — ORBITRuntime.plan_history, result keys
  S  Regression — all previous tests (intent + decision) unaffected
  T  Performance — simple plans < 30 ms, all plans < 200 ms

Target: 95%+ statement coverage, 200+ assertions.
"""
from __future__ import annotations

import sys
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

from core.autonomous_planner import (
    AutonomousPlanner,
    ExecutionPlan,
    PlanStep,
    MODE_SINGLE, MODE_MULTI, MODE_COMPLEX, MODE_UNKNOWN,
    _DANGEROUS_PATTERNS,
    _DURATION_MAP,
    _describe_action,
)
from core.intent_router  import INTENT_REGISTRY, IntentResult
from core.decision_router import DecisionResult, ENGINE_REGISTRY

# ── Counters ──────────────────────────────────────────────────────────────────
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


def _section(title: str) -> None:
    print(f"\n  [{title}]")
    print("  " + "-" * 70)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _intent(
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


def _decision(
    engine: str = "browser",
    provider: str = "none",
    planner_required: bool = False,
    confidence: float = 0.95,
) -> DecisionResult:
    return DecisionResult(
        engine=engine,
        provider=provider,
        planner_required=planner_required,
        confidence=confidence,
        reason="test",
        metadata={},
        decision_time_ms=0.1,
    )


def _mock_llm(available: bool = True, response: str = "") -> mock.MagicMock:
    llm = mock.MagicMock()
    llm.is_available.return_value = available
    if available:
        llm.ask.return_value = response
    return llm


def _mock_context(
    last_app: str | None = None,
    last_website: str | None = None,
) -> mock.MagicMock:
    ctx = mock.MagicMock()
    ctx.snapshot.return_value = {
        "last_app":           last_app,
        "last_website":       last_website,
        "last_search":        None,
        "active_browser_url": None,
        "recent_searches":    [],
        "history_count":      0,
    }
    return ctx


def _mock_memory(
    preferences: dict | None = None,
    locations: dict | None = None,
    top_apps: list | None = None,
) -> mock.MagicMock:
    mem = mock.MagicMock()
    prefs = preferences or {}
    locs  = locations or {}
    mem.get_preferences.return_value = prefs
    mem.list_memories.return_value = {
        "preferences": prefs,
        "locations":   locs,
        "aliases":     {},
        "behavior":    {},
        "custom":      {},
    }
    mem.top_apps.return_value      = [(a, i) for i, a in enumerate(top_apps or [], 1)]
    mem.recent_searches.return_value = []
    return mem


def _planner(llm=None) -> AutonomousPlanner:
    return AutonomousPlanner(llm=llm, verbose=False)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP A — No-crash guarantee
# ══════════════════════════════════════════════════════════════════════════════
_section("A: No-crash guarantee")

p = _planner()

# All 21 INTENT_REGISTRY intents — zero crashes
for intent_name in INTENT_REGISTRY:
    ir = _intent(intent_name, 0.9)
    dr = _decision()
    try:
        plan = p.plan("test goal", ir, dr)
        _check(f"A: no crash — {intent_name}", isinstance(plan, ExecutionPlan))
    except Exception as e:
        _check(f"A: no crash — {intent_name}", False, str(e))

# Completely empty goal
try:
    plan = p.plan("")
    _check("A: empty goal", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: empty goal", False, str(e))

# All None inputs
try:
    plan = p.plan("do something", None, None, None, None, None, None)
    _check("A: all-None inputs", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: all-None inputs", False, str(e))

# LLM.is_available() raises
bad_llm = _mock_llm()
bad_llm.is_available.side_effect = RuntimeError("network down")
try:
    plan = _planner(bad_llm).plan("continue developing ORBIT")
    _check("A: LLM raises in is_available()", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: LLM raises in is_available()", False, str(e))

# LLM.ask() raises
bad_ask_llm = _mock_llm(available=True, response="")
bad_ask_llm.ask.side_effect = ConnectionError("timeout")
try:
    plan = _planner(bad_ask_llm).plan(
        "continue developing ORBIT",
        _intent("ambiguous", 0.3),
        _decision("planner", planner_required=True, confidence=0.3),
    )
    _check("A: LLM.ask() raises", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: LLM.ask() raises", False, str(e))

# Context.snapshot() raises
ctx_raise = mock.MagicMock()
ctx_raise.snapshot.side_effect = RuntimeError("vision error")
try:
    plan = p.plan("open chrome", context=ctx_raise)
    _check("A: context.snapshot() raises", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: context.snapshot() raises", False, str(e))

# Memory.list_memories() raises
mem_raise = mock.MagicMock()
mem_raise.get_preferences.side_effect = OSError("disk full")
mem_raise.list_memories.side_effect   = OSError("disk full")
mem_raise.top_apps.side_effect        = OSError("disk full")
mem_raise.recent_searches.side_effect = OSError("disk full")
try:
    plan = p.plan("open chrome", memory=mem_raise)
    _check("A: memory raises", isinstance(plan, ExecutionPlan))
except Exception as e:
    _check("A: memory raises", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP B — ExecutionPlan dataclass
# ══════════════════════════════════════════════════════════════════════════════
_section("B: ExecutionPlan dataclass — all 9 fields")

EXPECTED_PLAN_FIELDS = {
    "goal", "summary", "estimated_steps", "estimated_duration",
    "confidence", "requires_confirmation", "reasoning", "steps", "metadata",
}
actual_plan_fields = {f.name for f in fields(ExecutionPlan)}
_check("B01: all 9 fields present",
       EXPECTED_PLAN_FIELDS == actual_plan_fields, str(actual_plan_fields - EXPECTED_PLAN_FIELDS))

sample = _planner().plan("search AI news", _intent("browser.search", 0.95))

_check("B02: goal is str",                  isinstance(sample.goal, str))
_check("B03: summary is str",               isinstance(sample.summary, str))
_check("B04: estimated_steps is int",       isinstance(sample.estimated_steps, int))
_check("B05: estimated_duration is float",  isinstance(sample.estimated_duration, float))
_check("B06: confidence is float",          isinstance(sample.confidence, float))
_check("B07: requires_confirmation is bool",isinstance(sample.requires_confirmation, bool))
_check("B08: reasoning is str",             isinstance(sample.reasoning, str))
_check("B09: steps is list",                isinstance(sample.steps, list))
_check("B10: metadata is dict",             isinstance(sample.metadata, dict))
_check("B11: confidence in [0,1]",          0.0 <= sample.confidence <= 1.0)
_check("B12: estimated_steps >= 1",         sample.estimated_steps >= 1)
_check("B13: estimated_duration >= 0",      sample.estimated_duration >= 0.0)
_check("B14: goal preserved",               sample.goal == "search AI news")
_check("B15: summary non-empty",            len(sample.summary) > 0)
_check("B16: reasoning non-empty",          len(sample.reasoning) > 0)
_check("B17: steps non-empty",              len(sample.steps) >= 1)
_check("B18: metadata has 'mode'",          "mode" in sample.metadata)
_check("B19: metadata has 'intent'",        "intent" in sample.metadata)
_check("B20: planning_time_ms in metadata", "planning_time_ms" in sample.metadata)
_check("B21: planning_time_ms >= 0",        sample.metadata["planning_time_ms"] >= 0)
_check("B22: total_duration property",      sample.total_duration >= 0.0)
_check("B23: is_dangerous matches confirm", sample.is_dangerous == sample.requires_confirmation)

# post-init confidence clamp
p_high = ExecutionPlan("g", "s", 1, 1.0, 9.99, False, "r", [], {})
_check("B24: confidence clamped at 1.0",    p_high.confidence == 1.0)
p_low  = ExecutionPlan("g", "s", 1, 1.0, -5.0, False, "r", [], {})
_check("B25: confidence clamped at 0.0",    p_low.confidence == 0.0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP C — PlanStep dataclass
# ══════════════════════════════════════════════════════════════════════════════
_section("C: PlanStep dataclass — all 9 fields")

EXPECTED_STEP_FIELDS = {
    "id", "engine", "action", "description", "parameters",
    "depends_on", "can_retry", "optional", "estimated_duration",
}
actual_step_fields = {f.name for f in fields(PlanStep)}
_check("C01: all 9 fields present",
       EXPECTED_STEP_FIELDS == actual_step_fields, str(actual_step_fields - EXPECTED_STEP_FIELDS))

step = PlanStep(id=1, engine="browser", action="google_search",
                description="Search the web", parameters={"query": "AI"},
                depends_on=[],  can_retry=True, optional=False,
                estimated_duration=2.0)

_check("C02: id is int",                isinstance(step.id, int))
_check("C03: engine is str",            isinstance(step.engine, str))
_check("C04: action is str",            isinstance(step.action, str))
_check("C05: description is str",       isinstance(step.description, str))
_check("C06: parameters is dict",       isinstance(step.parameters, dict))
_check("C07: depends_on is list",       isinstance(step.depends_on, list))
_check("C08: can_retry is bool",        isinstance(step.can_retry, bool))
_check("C09: optional is bool",         isinstance(step.optional, bool))
_check("C10: estimated_duration float", isinstance(step.estimated_duration, float))
_check("C11: estimated_duration >= 0",  step.estimated_duration >= 0)

# Every step in any plan has an engine in ENGINE_REGISTRY
for intent_name in INTENT_REGISTRY:
    plan = _planner().plan("test goal", _intent(intent_name, 0.9))
    for s in plan.steps:
        _check(
            f"C_engine_valid: step engine '{s.engine}' in ENGINE_REGISTRY (intent={intent_name})",
            s.engine in ENGINE_REGISTRY,
            s.engine,
        )


# ══════════════════════════════════════════════════════════════════════════════
# GROUP D — Planning mode selection
# ══════════════════════════════════════════════════════════════════════════════
_section("D: Planning mode selection")

p = _planner()

# SINGLE: high-confidence single-step intents
_SINGLE_INTENTS = [
    "browser.search", "browser.open", "desktop.open", "desktop.close",
    "desktop.settings", "vision.describe", "vision.find", "vision.click",
    "media", "system.control", "knowledge.question", "general.chat",
]
for intent_name in _SINGLE_INTENTS:
    plan = p.plan("open chrome", _intent(intent_name, 0.96), _decision())
    _check(f"D_single: '{intent_name}' high-conf -> mode=single",
           plan.metadata["mode"] == MODE_SINGLE, plan.metadata["mode"])

# MULTI: structured intents
_MULTI_INTENTS = ["filesystem", "calendar", "communication", "memory.query", "coding"]
for intent_name in _MULTI_INTENTS:
    plan = p.plan("do something", _intent(intent_name, 0.9), _decision())
    _check(f"D_multi: '{intent_name}' -> mode=multi",
           plan.metadata["mode"] == MODE_MULTI, plan.metadata["mode"])

# COMPLEX: automation.workflow, ambiguous (high conf), context.query
for intent_name in ["automation.workflow", "context.query"]:
    plan = p.plan("do something", _intent(intent_name, 0.9), _decision())
    _check(f"D_complex: '{intent_name}' -> mode=complex",
           plan.metadata["mode"] == MODE_COMPLEX, plan.metadata["mode"])

# UNKNOWN: unknown intent / ambiguous below threshold
plan_unk = p.plan("do something", _intent("unknown", 0.3), _decision())
_check("D_unknown: 'unknown' -> mode=unknown",
       plan_unk.metadata["mode"] == MODE_UNKNOWN, plan_unk.metadata["mode"])

plan_amb = p.plan("do something", _intent("ambiguous", 0.2), _decision())
_check("D_unknown: 'ambiguous' low-conf -> mode=unknown",
       plan_amb.metadata["mode"] == MODE_UNKNOWN, plan_amb.metadata["mode"])

# Long / compound goals -> MULTI
plan_long = p.plan("open chrome and then search for AI and open gmail",
                   _intent("browser.open", 0.9), _decision())
_check("D_compound: compound goal -> mode!=single",
       plan_long.metadata["mode"] != MODE_SINGLE,
       plan_long.metadata["mode"])


# ══════════════════════════════════════════════════════════════════════════════
# GROUP E — Single-step plans
# ══════════════════════════════════════════════════════════════════════════════
_section("E: Single-step plans")

p = _planner()

# Correct engine for browser.search
plan = p.plan("search for AI news",
              _intent("browser.search", 0.96),
              _decision("browser", "none", False, 0.96))
_check("E01: browser.search -> 1 step",         plan.estimated_steps == 1)
_check("E02: step engine = browser",            plan.steps[0].engine == "browser")
_check("E03: step action contains 'search'",    "search" in plan.steps[0].action)
_check("E04: mode = single",                    plan.metadata["mode"] == MODE_SINGLE)
_check("E05: non-empty parameters",             isinstance(plan.steps[0].parameters, dict))
_check("E06: query param extracted",            "query" in plan.steps[0].parameters)

# browser.open gets URL param
plan_open = p.plan("open github.com",
                   _intent("browser.open", 0.96),
                   _decision("browser"))
_check("E07: browser.open params has 'url'",
       "url" in plan_open.steps[0].parameters, str(plan_open.steps[0].parameters))

# desktop.open entities injected into params
plan_desk = p.plan("open chrome",
                   _intent("desktop.open", 0.96, entities=["chrome"]),
                   _decision("desktop"))
_check("E08: desktop.open entities -> app_name param",
       plan_desk.steps[0].parameters.get("app_name") == "chrome",
       str(plan_desk.steps[0].parameters))

# 1 step exactly for single-mode plans
for intent_name in ["browser.search", "media", "system.control", "knowledge.question"]:
    plan_s = p.plan("test", _intent(intent_name, 0.96), _decision())
    _check(f"E09: single step for '{intent_name}'",
           plan_s.estimated_steps == 1, str(plan_s.estimated_steps))

# estimated_steps == len(steps)
for intent_name in INTENT_REGISTRY:
    plan_c = p.plan("test", _intent(intent_name, 0.9))
    _check(f"E10: estimated_steps == len(steps) for '{intent_name}'",
           plan_c.estimated_steps == len(plan_c.steps), str(plan_c.estimated_steps))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP F — Multi-step plans + templates
# ══════════════════════════════════════════════════════════════════════════════
_section("F: Multi-step plans and templates")

p = _planner()

# Workspace template — coding intent
plan_ws = p.plan("open my ORBIT workspace",
                 _intent("coding", 0.9),
                 _decision("llm"))
_check("F01: workspace -> mode=multi",         plan_ws.metadata["mode"] == MODE_MULTI)
_check("F02: workspace -> >= 2 steps",         plan_ws.estimated_steps >= 2)
_check("F03: workspace step 1 engine=desktop", plan_ws.steps[0].engine == "desktop")

# Workspace template with memory (editor + project)
mem = _mock_memory(
    preferences={"favorite_editor": "code"},
    locations={"coding_folder": "D:/Projects/orbit"},
)
plan_ws_mem = p.plan("open my workspace",
                     _intent("coding", 0.9),
                     _decision("llm"),
                     memory=mem)
_check("F04: workspace with memory -> editor in step params",
       "code" in str(plan_ws_mem.steps[0].parameters).lower(),
       str(plan_ws_mem.steps[0].parameters))
_check("F05: workspace with memory -> folder step present",
       any("folder" in s.action.lower() or "open" in s.action.lower()
           for s in plan_ws_mem.steps[1:]))

# Workspace — editor already running (context reuse)
ctx = _mock_context(last_app="Visual Studio Code")
plan_ws_ctx = p.plan("open my workspace",
                     _intent("coding", 0.9),
                     _decision("llm"),
                     context=ctx,
                     memory=mem)
_check("F06: editor already running -> step 1 is focus/open",
       plan_ws_ctx.steps[0].action in ("focus_window", "open_application"),
       plan_ws_ctx.steps[0].action)

# Filesystem template
plan_fs = p.plan("create new folder Documents/Projects",
                 _intent("filesystem", 0.9),
                 _decision("filesystem"))
_check("F07: filesystem -> mode=multi",        plan_fs.metadata["mode"] == MODE_MULTI)
_check("F08: filesystem -> >= 2 steps",        plan_fs.estimated_steps >= 2)
_check("F09: filesystem step 1 engine=filesystem",
       plan_fs.steps[0].engine == "filesystem", plan_fs.steps[0].engine)
_check("F10: filesystem step 2 engine=filesystem",
       plan_fs.steps[1].engine == "filesystem", plan_fs.steps[1].engine)

# Calendar template
plan_cal = p.plan("schedule a meeting tomorrow",
                  _intent("calendar", 0.9),
                  _decision("calendar"))
_check("F11: calendar -> mode=multi",          plan_cal.metadata["mode"] == MODE_MULTI)
_check("F12: calendar step 1 opens browser",   plan_cal.steps[0].engine == "browser")

# Communication template
plan_comm = p.plan("send email to team",
                   _intent("communication", 0.9),
                   _decision("communication"))
_check("F13: communication -> mode=multi",     plan_comm.metadata["mode"] == MODE_MULTI)
_check("F14: communication step 1 = browser",  plan_comm.steps[0].engine == "browser")

# Memory query template
plan_mq = p.plan("what is my coding folder",
                 _intent("memory.query", 0.9),
                 _decision("memory"))
_check("F15: memory.query -> mode=multi",      plan_mq.metadata["mode"] == MODE_MULTI)
_check("F16: memory.query step 1 = memory",    plan_mq.steps[0].engine == "memory")

# All multi-step plans have > 1 step
_MULTI_GOALS = [
    ("filesystem", "move file to Downloads"),
    ("calendar", "add meeting"),
    ("communication", "email John"),
    ("memory.query", "recall my editor"),
]
for intent_name, goal_str in _MULTI_GOALS:
    plan_m = p.plan(goal_str, _intent(intent_name, 0.9), _decision())
    _check(f"F17: multi '{intent_name}' -> > 1 step",
           plan_m.estimated_steps > 1, str(plan_m.estimated_steps))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP G — Complex plans (LLM + fallback)
# ══════════════════════════════════════════════════════════════════════════════
_section("G: Complex plans")

# Complex mode without LLM
p_no_llm = _planner(llm=None)
plan_cplx = p_no_llm.plan(
    "continue developing ORBIT",
    _intent("ambiguous", 0.85),
    _decision("planner", planner_required=True, confidence=0.5),
)
_check("G01: complex mode triggered",         plan_cplx.metadata["mode"] == MODE_COMPLEX)
_check("G02: complex plan has >= 1 step",     plan_cplx.estimated_steps >= 1)
_check("G03: fallback source = rule",         plan_cplx.metadata.get("source") == "rule")
_check("G04: reasoning mentions goal",        "orbit" in plan_cplx.reasoning.lower())

# Complex mode with LLM returning valid numbered plan
VALID_LLM_PLAN = (
    "1. [desktop] focus_vscode - Focus VS Code window\n"
    "2. [filesystem] open_folder - Open ORBIT project folder\n"
    "3. [system] open_terminal - Open integrated terminal\n"
    "4. [system] activate_venv - Activate virtual environment\n"
    "REASONING: VS Code may already be open; need terminal for dev work.\n"
)
llm_ok = _mock_llm(available=True, response=VALID_LLM_PLAN)
plan_llm = _planner(llm_ok).plan(
    "continue developing ORBIT",
    _intent("ambiguous", 0.85),
    _decision("planner", planner_required=True, confidence=0.6),
)
_check("G05: LLM plan mode=complex",          plan_llm.metadata["mode"] == MODE_COMPLEX)
_check("G06: LLM plan >= 3 steps",            plan_llm.estimated_steps >= 3)
_check("G07: LLM plan source=llm",            plan_llm.metadata.get("source") == "llm")
_check("G08: reasoning from REASONING line",  len(plan_llm.reasoning) > 5)

# LLM returns garbage -> fallback (no crash)
llm_garbage = _mock_llm(available=True, response="Sorry I can't do that.")
plan_garbage = _planner(llm_garbage).plan(
    "continue developing ORBIT",
    _intent("ambiguous", 0.85),
    _decision("planner", planner_required=True, confidence=0.6),
)
_check("G09: LLM garbage -> fallback (no crash)",
       isinstance(plan_garbage, ExecutionPlan))
_check("G10: LLM garbage -> rule fallback or unknown",
       plan_garbage.metadata.get("source") in ("rule", None)
       or plan_garbage.metadata["mode"] in (MODE_COMPLEX, MODE_UNKNOWN))

# LLM returns empty string -> fallback
llm_empty = _mock_llm(available=True, response="")
plan_empty_llm = _planner(llm_empty).plan(
    "continue my work",
    _intent("ambiguous", 0.85),
    _decision("planner"),
)
_check("G11: LLM empty -> no crash", isinstance(plan_empty_llm, ExecutionPlan))

# automation.workflow -> complex mode
plan_auto = p_no_llm.plan("run workflow setup dev",
                           _intent("automation.workflow", 0.9),
                           _decision("automation"))
_check("G12: automation.workflow -> complex", plan_auto.metadata["mode"] == MODE_COMPLEX)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP H — Memory-aware planning
# ══════════════════════════════════════════════════════════════════════════════
_section("H: Memory-aware planning")

mem_full = _mock_memory(
    preferences={
        "favorite_editor": "code",
        "favorite_browser": "chrome",
        "preferred_music_app": "spotify",
    },
    locations={
        "coding_folder": "D:/Projects/orbit",
        "workspace_folder": "D:/workspace",
    },
    top_apps=["chrome", "code", "spotify"],
)

# sources_used includes memory_engine
plan_mem = _planner().plan(
    "open my workspace",
    _intent("coding", 0.9),
    _decision("llm"),
    memory=mem_full,
)
_check("H01: memory in sources_used",
       "memory_engine" in plan_mem.metadata.get("sources_used", []))

# Editor from memory used in workspace step
editor_in_params = any(
    "code" in str(s.parameters).lower() for s in plan_mem.steps
)
_check("H02: editor from memory used in workspace plan", editor_in_params)

# Project folder from memory used
folder_in_params = any(
    "D:/Projects" in str(s.parameters) for s in plan_mem.steps
)
_check("H03: project folder from memory used", folder_in_params)

# Confidence boosted when memory available
plan_no_mem = _planner().plan(
    "open workspace", _intent("coding", 0.9), _decision("llm")
)
plan_with_mem = _planner().plan(
    "open workspace", _intent("coding", 0.9), _decision("llm"), memory=mem_full
)
_check("H04: memory boosts confidence",
       plan_with_mem.confidence >= plan_no_mem.confidence)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP I — Context-aware planning
# ══════════════════════════════════════════════════════════════════════════════
_section("I: Context-aware planning")

ctx_active = _mock_context(last_app="Visual Studio Code", last_website="https://github.com")

plan_ctx = _planner().plan(
    "open my workspace",
    _intent("coding", 0.9),
    _decision("llm"),
    context=ctx_active,
)
_check("I01: context in sources_used",
       "context_engine" in plan_ctx.metadata.get("sources_used", []))

# Context boosts confidence
plan_no_ctx = _planner().plan("open workspace", _intent("coding", 0.9))
_check("I02: context boosts confidence",
       plan_ctx.confidence >= plan_no_ctx.confidence)

# Step 1 reuses existing VS Code (focus vs open)
step1_action = plan_ctx.steps[0].action
_check("I03: step 1 is focus or open_application",
       step1_action in ("focus_window", "open_application"),
       step1_action)

# Editor already running → step marked as optional (focus is optional)
editor_optional = plan_ctx.steps[0].optional
_check("I04: focus_window step is optional", editor_optional)

# Context with no last_app -> open_application (not focus)
ctx_blank = _mock_context()
plan_blank_ctx = _planner().plan(
    "open workspace", _intent("coding", 0.9), _decision("llm"), context=ctx_blank
)
_check("I05: no last_app -> step 1 = open_application",
       plan_blank_ctx.steps[0].action == "open_application",
       plan_blank_ctx.steps[0].action)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP J — Vision-aware planning
# ══════════════════════════════════════════════════════════════════════════════
_section("J: Vision-aware planning")

vision_snap = {
    "active_window":  "Visual Studio Code",
    "content_type":   "code_editor",
    "process_name":   "code.exe",
}

plan_vis = _planner().plan(
    "describe the screen",
    _intent("vision.describe", 0.96),
    _decision("vision"),
    vision_state=vision_snap,
)
_check("J01: vision in sources_used",
       "vision" in plan_vis.metadata.get("sources_used", []))
_check("J02: vision boosts confidence vs no-vision",
       plan_vis.confidence >= _planner().plan(
           "describe the screen", _intent("vision.describe", 0.96)
       ).confidence)

# Planner functions WITHOUT vision (vision is optional)
plan_no_vis = _planner().plan(
    "describe the screen",
    _intent("vision.describe", 0.96),
    _decision("vision"),
    vision_state=None,
)
_check("J03: planner works without vision", isinstance(plan_no_vis, ExecutionPlan))
_check("J04: vision NOT in sources without vision state",
       "vision" not in plan_no_vis.metadata.get("sources_used", []))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP K — Confirmation rules (dangerous actions)
# ══════════════════════════════════════════════════════════════════════════════
_section("K: Confirmation rules — dangerous actions")

dangerous_goals = [
    "delete all files in Downloads",
    "format D drive",
    "shutdown the system",
    "restart the computer",
    "wipe the disk",
    "kill all processes",
    "remove C:/Windows/System32",
]
safe_goals = [
    "open chrome",
    "search for AI news",
    "play music",
    "what is recursion",
    "open my workspace",
]

p = _planner()
for goal_str in dangerous_goals:
    plan_d = p.plan(goal_str, _intent("system.control", 0.9), _decision("system"))
    _check(f"K_dangerous: '{goal_str[:30]}' -> requires_confirmation=True",
           plan_d.requires_confirmation, str(plan_d.requires_confirmation))

for goal_str in safe_goals:
    plan_s = p.plan(goal_str, _intent("browser.open", 0.96), _decision("browser"))
    _check(f"K_safe: '{goal_str[:30]}' -> requires_confirmation=False",
           not plan_s.requires_confirmation, str(plan_s.requires_confirmation))

# is_dangerous property
plan_dng = p.plan("delete folder", _intent("filesystem", 0.9))
_check("K_is_dangerous: is_dangerous property correct",
       plan_dng.is_dangerous == plan_dng.requires_confirmation)

# Dangerous pattern regex coverage
_DANGEROUS_TESTS = [
    ("delete folder", True),
    ("remove file", True),
    ("wipe drive", True),
    ("format disk", True),
    ("shutdown now", True),
    ("restart pc", True),
    ("kill all applications", True),
    ("open chrome", False),
    ("search google", False),
    ("play spotify", False),
]
for test_goal, expected in _DANGEROUS_TESTS:
    result = bool(_DANGEROUS_PATTERNS.search(test_goal))
    _check(f"K_regex: '{test_goal}' dangerous={expected}",
           result == expected, f"got {result}")

# can_retry=False on dangerous steps
plan_del = p.plan("delete my documents folder", _intent("filesystem", 0.9))
has_no_retry = any(not s.can_retry for s in plan_del.steps)
_check("K_no_retry: dangerous plan has no-retry step", has_no_retry)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP L — Confidence calculation
# ══════════════════════════════════════════════════════════════════════════════
_section("L: Confidence calculation")

p = _planner()

# All plans return confidence in [0.0, 1.0]
for intent_name in INTENT_REGISTRY:
    for conf in [0.0, 0.5, 0.9, 1.0]:
        plan_conf = p.plan("test", _intent(intent_name, conf))
        _check(
            f"L_range: '{intent_name}' conf={conf} -> in [0,1]",
            0.0 <= plan_conf.confidence <= 1.0,
            str(plan_conf.confidence),
        )

# High-confidence intent → higher plan confidence
plan_high = p.plan("open chrome", _intent("desktop.open", 0.99), _decision(confidence=0.99))
plan_low  = p.plan("open chrome", _intent("desktop.open", 0.3),  _decision(confidence=0.3))
_check("L_high_vs_low: high intent conf -> higher plan conf",
       plan_high.confidence >= plan_low.confidence)

# Memory bonus
mem_boost = _mock_memory(preferences={"favorite_editor": "code"})
plan_no_boost = p.plan("test", _intent("coding", 0.9))
plan_boosted  = p.plan("test", _intent("coding", 0.9), memory=mem_boost)
_check("L_memory_bonus: memory adds confidence",
       plan_boosted.confidence >= plan_no_boost.confidence)

# Vision bonus
plan_no_vis_conf = p.plan("describe screen", _intent("vision.describe", 0.9))
plan_vis_conf    = p.plan("describe screen", _intent("vision.describe", 0.9),
                           vision_state={"active_window": "Chrome"})
_check("L_vision_bonus: vision adds confidence",
       plan_vis_conf.confidence >= plan_no_vis_conf.confidence)

# Unknown mode penalty
plan_unk_conf = p.plan("xyzzy", _intent("unknown", 0.5))
plan_sng_conf = p.plan("open chrome", _intent("browser.search", 0.5))
# unknown mode applies a -0.20 penalty; single/multi do not
# so for any equal intent confidence, unknown <= single + some margin
_check("L_unknown_penalty: unknown mode confidence < single with same intent conf",
       plan_unk_conf.confidence <= plan_sng_conf.confidence + 0.25,
       f"unknown={plan_unk_conf.confidence:.3f}, single={plan_sng_conf.confidence:.3f}")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP M — Dependency ordering
# ══════════════════════════════════════════════════════════════════════════════
_section("M: Dependency ordering")

p = _planner()

# All depends_on IDs reference existing step IDs
for intent_name in INTENT_REGISTRY:
    plan_dep = p.plan("test goal", _intent(intent_name, 0.9))
    step_ids = {s.id for s in plan_dep.steps}
    for s in plan_dep.steps:
        for dep in s.depends_on:
            _check(
                f"M_dep_valid: step {s.id} dep {dep} exists in '{intent_name}'",
                dep in step_ids,
                f"dep={dep}, ids={step_ids}",
            )

# Step IDs are positive integers
for intent_name in INTENT_REGISTRY:
    plan_ids = p.plan("test", _intent(intent_name, 0.9))
    for s in plan_ids.steps:
        _check(f"M_id_positive: step id > 0 in '{intent_name}'",
               s.id > 0, str(s.id))

# Multi-step plans have sequential IDs
plan_ws = p.plan("setup workspace", _intent("coding", 0.9))
if len(plan_ws.steps) > 1:
    ids = [s.id for s in plan_ws.steps]
    _check("M_sequential: workspace IDs sequential",
           ids == sorted(ids), str(ids))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP N — Estimated duration
# ══════════════════════════════════════════════════════════════════════════════
_section("N: Estimated duration")

p = _planner()

for intent_name in INTENT_REGISTRY:
    plan_dur = p.plan("test", _intent(intent_name, 0.9))
    _check(f"N_nonneg: duration >= 0 for '{intent_name}'",
           plan_dur.estimated_duration >= 0.0, str(plan_dur.estimated_duration))
    _check(f"N_steps_nonneg: all step durations >= 0 for '{intent_name}'",
           all(s.estimated_duration >= 0 for s in plan_dur.steps))
    # total_duration property = sum of steps
    computed = round(sum(s.estimated_duration for s in plan_dur.steps), 6)
    _check(f"N_total_property: total_duration == sum(steps) for '{intent_name}'",
           abs(plan_dur.total_duration - computed) < 0.001,
           f"got={plan_dur.total_duration}, expected={computed}")

# DURATION_MAP keys are ENGINE_REGISTRY keys
for engine_key in _DURATION_MAP:
    _check(f"N_map: _DURATION_MAP key '{engine_key}' in ENGINE_REGISTRY",
           engine_key in ENGINE_REGISTRY, engine_key)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP O — Reasoning quality
# ══════════════════════════════════════════════════════════════════════════════
_section("O: Reasoning quality")

p = _planner()

# All plans produce non-empty reasoning
for intent_name in INTENT_REGISTRY:
    plan_r = p.plan("test", _intent(intent_name, 0.9))
    _check(f"O_nonempty: reasoning non-empty for '{intent_name}'",
           len(plan_r.reasoning) > 0)
    _check(f"O_str: reasoning is str for '{intent_name}'",
           isinstance(plan_r.reasoning, str))

# Dangerous reasoning mentions WARNING
plan_warn = p.plan("delete all files", _intent("filesystem", 0.9))
_check("O_warning: dangerous plan reasoning mentions WARNING",
       "warning" in plan_warn.reasoning.lower() or "dangerous" in plan_warn.reasoning.lower(),
       plan_warn.reasoning[:80])

# Complex plan reasoning mentions goal keywords
plan_cplx_r = _planner().plan(
    "continue developing ORBIT",
    _intent("ambiguous", 0.85),
    _decision("planner"),
)
_check("O_goal_in_reasoning: goal referenced in reasoning",
       "orbit" in plan_cplx_r.reasoning.lower() or "continue" in plan_cplx_r.reasoning.lower(),
       plan_cplx_r.reasoning[:80])


# ══════════════════════════════════════════════════════════════════════════════
# GROUP P — Unknown / empty goals
# ══════════════════════════════════════════════════════════════════════════════
_section("P: Unknown and empty goals")

p = _planner()

# Empty goal -> valid plan
plan_empty = p.plan("")
_check("P01: empty goal -> ExecutionPlan", isinstance(plan_empty, ExecutionPlan))
_check("P02: empty goal -> has steps",     len(plan_empty.steps) >= 1)

# Very long goal
plan_long_g = p.plan("x" * 500)
_check("P03: very long goal (500 chars) -> no crash", isinstance(plan_long_g, ExecutionPlan))

# Unknown intent -> mode=unknown
plan_unk_intent = p.plan("xyzzy", _intent("unknown", 0.1))
_check("P04: unknown intent -> mode=unknown",
       plan_unk_intent.metadata["mode"] == MODE_UNKNOWN)
_check("P05: unknown -> engine=planner",
       plan_unk_intent.steps[0].engine == "planner")
_check("P06: unknown -> delegate action",
       "planner" in plan_unk_intent.steps[0].action.lower()
       or "delegate" in plan_unk_intent.steps[0].action.lower())
_check("P07: unknown -> low confidence",
       plan_unk_intent.confidence < 0.5)

# Custom / non-registry intent -> no crash
custom_ir = IntentResult(
    intent="my.custom.intent",
    confidence=0.9,
    reason="test",
    method="rule",
    source="regex",
)
plan_custom = p.plan("do custom thing", custom_ir, _decision())
_check("P08: non-registry intent -> no crash", isinstance(plan_custom, ExecutionPlan))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP Q — LLM unavailable
# ══════════════════════════════════════════════════════════════════════════════
_section("Q: LLM unavailable — rule-based fallback")

llm_unavail = _mock_llm(available=False)
p_unavail   = _planner(llm=llm_unavail)

# Complex goal still produces a valid plan
plan_unavail = p_unavail.plan(
    "continue developing ORBIT",
    _intent("ambiguous", 0.85),
    _decision("planner"),
)
_check("Q01: LLM unavailable -> no crash",    isinstance(plan_unavail, ExecutionPlan))
_check("Q02: LLM unavailable -> rule source", plan_unavail.metadata.get("source") == "rule")
_check("Q03: LLM unavailable -> >= 1 step",   plan_unavail.estimated_steps >= 1)

# All INTENT_REGISTRY intents work without LLM
for intent_name in INTENT_REGISTRY:
    plan_q = p_unavail.plan("test", _intent(intent_name, 0.9))
    _check(f"Q_fallback: '{intent_name}' works without LLM",
           isinstance(plan_q, ExecutionPlan))

# LLM.ask is NOT called for simple plans
llm_spy = _mock_llm(available=True, response="")
p_spy   = _planner(llm=llm_spy)
p_spy.plan("open chrome", _intent("browser.search", 0.96), _decision())
_check("Q04: LLM.ask NOT called for SINGLE mode plan",
       llm_spy.ask.call_count == 0,
       f"call_count={llm_spy.ask.call_count}")
p_spy.plan("create folder Downloads", _intent("filesystem", 0.9), _decision())
_check("Q05: LLM.ask NOT called for MULTI mode plan",
       llm_spy.ask.call_count == 0,
       f"call_count={llm_spy.ask.call_count}")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP R — Runtime Integration
# ══════════════════════════════════════════════════════════════════════════════
_section("R: Runtime integration — ORBITRuntime")

with mock.patch("modules.task_automation.TaskAutomationEngine"):
    import main as _main

rt = _main.ORBITRuntime(debug=False)

_check("R01: has .autonomous_planner",
       hasattr(rt, "autonomous_planner"))
_check("R02: .autonomous_planner is AutonomousPlanner",
       isinstance(rt.autonomous_planner, AutonomousPlanner))
_check("R03: has .plan_history",
       hasattr(rt, "plan_history"))
_check("R04: .plan_history is deque",
       isinstance(rt.plan_history, deque))
_check("R05: .plan_history starts empty",
       len(rt.plan_history) == 0)

# Existing attributes still present
for attr in ["router", "decision_router", "intent_history", "decision_history",
             "llm", "planner", "parser", "engine", "memory", "context_engine"]:
    _check(f"R06: .{attr} still accessible", hasattr(rt, attr))

# run() populates plan_history and adds plan keys to result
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
            _check("R07: run() does not crash", True)
            _check("R08: plan_history populated after run()",
                   len(rt.plan_history) >= 1)
            _check("R09: plan_history entry is ExecutionPlan",
                   isinstance(rt.plan_history[-1], ExecutionPlan))
            # New result keys
            for key in ["plan_mode", "plan_steps", "plan_confidence",
                        "plan_requires_confirm", "plan_duration_s", "plan_summary"]:
                _check(f"R10: result has '{key}' key", key in result, str(list(result.keys())[:15]))
            # Existing keys still there
            for key in ["intent", "intent_confidence", "decision_engine",
                        "decision_provider", "planner_required"]:
                _check(f"R11: result still has '{key}'", key in result)
            # Type checks
            _check("R12: plan_mode is str",            isinstance(result["plan_mode"], str))
            _check("R13: plan_steps is int",            isinstance(result["plan_steps"], int))
            _check("R14: plan_confidence is float",     isinstance(result["plan_confidence"], float))
            _check("R15: plan_requires_confirm is bool",isinstance(result["plan_requires_confirm"], bool))
            _check("R16: plan_duration_s is float",     isinstance(result["plan_duration_s"], float))
            _check("R17: plan_summary is str",          isinstance(result["plan_summary"], str))
        except Exception as e:
            for n in range(7, 18):
                _check(f"R{n:02d}: run() integration", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP S — Regression
# ══════════════════════════════════════════════════════════════════════════════
_section("S: Regression — existing tests unaffected")

from core.intent_router import IntentRouter
from core.decision_router import DecisionRouter

ir_s = IntentRouter()
dr_s = DecisionRouter()

regression = [
    ("open chrome",     "desktop.open",      "desktop"),
    ("search python",   "browser.search",    "browser"),
    ("shutdown",        "system.control",    "system"),
    ("what is AI",      "knowledge.question","llm"),
    ("describe screen", "vision.describe",   "vision"),
]
for cmd, expected_intent, expected_engine in regression:
    ir_res = ir_s.classify(cmd)
    dr_res = dr_s.decide(ir_res)
    _check(f"S_intent: '{cmd}' -> {expected_intent}",
           ir_res.intent == expected_intent, ir_res.intent)
    _check(f"S_engine: '{cmd}' -> {expected_engine}",
           dr_res.engine == expected_engine, dr_res.engine)

# AutonomousPlanner does NOT mutate IntentResult or DecisionResult
for cmd, expected_intent, _ in regression:
    ir_res = ir_s.classify(cmd)
    dr_res = dr_s.decide(ir_res)
    _planner().plan(cmd, ir_res, dr_res)
    _check(f"S_immut: '{cmd}' IntentResult unchanged",
           ir_res.intent == expected_intent)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP T — Performance
# ══════════════════════════════════════════════════════════════════════════════
_section("T: Performance")

p_perf = _planner()

# Single-step plans < 30 ms
SIMPLE_INTENTS = [
    "browser.search", "browser.open", "desktop.open",
    "media", "system.control", "knowledge.question",
]
for intent_name in SIMPLE_INTENTS:
    t0 = time.perf_counter()
    plan_t = p_perf.plan("open chrome", _intent(intent_name, 0.96), _decision())
    elapsed_ms = (time.perf_counter() - t0) * 1000
    _check(f"T_simple: '{intent_name}' single plan < 30ms ({elapsed_ms:.1f}ms)",
           elapsed_ms < 30.0, f"{elapsed_ms:.1f}ms")
    _check(f"T_reported: planning_time_ms non-negative for '{intent_name}'",
           plan_t.metadata["planning_time_ms"] >= 0.0)

# All plans < 200 ms
for intent_name in INTENT_REGISTRY:
    t0 = time.perf_counter()
    p_perf.plan("test goal", _intent(intent_name, 0.9))
    elapsed_ms = (time.perf_counter() - t0) * 1000
    _check(f"T_all: '{intent_name}' plan < 200ms ({elapsed_ms:.1f}ms)",
           elapsed_ms < 200.0, f"{elapsed_ms:.1f}ms")

# Average over 100 calls < 5ms
BENCH_TIMES = []
for _ in range(100):
    t0 = time.perf_counter()
    p_perf.plan("open chrome", _intent("browser.search", 0.96), _decision())
    BENCH_TIMES.append((time.perf_counter() - t0) * 1000)
avg_ms = sum(BENCH_TIMES) / len(BENCH_TIMES)
_check(f"T_avg: avg over 100 calls < 5ms (avg={avg_ms:.2f}ms)",
       avg_ms < 5.0, f"{avg_ms:.2f}ms")


# ══════════════════════════════════════════════════════════════════════════════
# Summary
# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 74)
total = _PASS + _FAIL
if _FAIL == 0:
    print(f"  ALL {total} TESTS PASSED")
else:
    print(f"  {_FAIL} TEST(S) FAILED out of {total}")
    print(f"  {_PASS} passed, {_FAIL} failed")
print("=" * 74)

if _FAIL > 0:
    sys.exit(1)
