"""
ORBIT — tests/test_agent_controller.py
==========================================
Comprehensive unit test suite for core/agent_controller.py (Phase 6).

Groups
------
  A  No-crash guarantee — empty text, None components, bad states
  B  AgentState — all 9 states, is_terminal(), string comparison
  C  AgentRequest — all 7 fields, __post_init__ validation, to_dict()
  D  AgentResponse — all 16 fields, to_dict(), defaults
  E  AgentMetrics — all fields, record via _record_metrics, derived props
  F  AgentController init — all subsystems wired, state=IDLE
  G  handle() — simple request, returns AgentResponse, fields populated
  H  Clarification gate — low conf + short input -> needs_clarification=True
  I  Clarification gate — high conf -> no clarification
  J  Confirmation gate — destructive intents -> needs_confirmation=True
  K  Confirmation gate — non-destructive -> no confirmation
  L  Memory consultation — memory keywords trigger consult
  M  Memory consultation — no keywords -> not consulted
  N  Context consultation — context reference resolved
  O  Provider selection — select_provider called, provider in response
  P  Planning decision — planner intents trigger planner_used=True
  Q  Planning decision — simple intents skip planning
  R  Vision flag — vision intents set vision_used=True
  S  Metrics accumulation — multiple requests update all counters
  T  State transitions — IDLE->THINKING->PLANNING->EXECUTING->COMPLETED
  U  get_status() — all expected keys present, values accurate
  V  get_metrics_report() — all expected keys, provider_usage breakdown
  W  History — history deque populated, capped at REQUEST_HISTORY_SIZE
  X  _composite_confidence — formula correct to ±0.01
  Y  _intent_to_task — known intents mapped, unknown -> 'general'
  Z  Runtime integration — ORBITRuntime has .agent_controller attribute
  AA Regression — all previous pipeline components unaffected
  AB Performance — simple request handled < 40ms
  AC Error path — _error_response returns success=False, state=FAILED

Target: 95%+ coverage, 350+ assertions.
"""
from __future__ import annotations

import os
import sys
import time
import uuid
from dataclasses import fields
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv()

from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
    AgentMetrics,
    CLARIFICATION_THRESHOLD,
    CONFIRMATION_THRESHOLD,
    REQUEST_HISTORY_SIZE,
    METRICS_HISTORY_SIZE,
    _DESTRUCTIVE_INTENTS,
    _PLANNING_INTENTS,
    _VISION_INTENTS,
    _MEMORY_INTENTS,
    _CONTEXT_INTENTS,
)

# ── Counters ──────────────────────────────────────────────────────────────────

def _check(name: str, condition: bool, detail: str = "") -> None:
    msg = f"[FAIL] {name}"
    if detail:
        msg += f" (detail: {detail})"
    assert condition, msg


def _section(title: str) -> None:
    pass
# ── Fixtures ──────────────────────────────────────────────────────────────────

def _mock_intent(intent: str = "desktop.open", confidence: float = 0.90,
                 method: str = "keyword", reason: str = "") -> mock.MagicMock:
    ir = mock.MagicMock()
    ir.intent     = intent
    ir.confidence = confidence
    ir.method     = method
    ir.source     = "cli"
    ir.entities   = {}
    ir.reason     = reason or f"matched {intent}"
    ir.classification_time_ms = 1.0
    return ir


def _mock_decision(engine: str = "desktop", provider: str = "none",
                   planner_required: bool = False, confidence: float = 0.85) -> mock.MagicMock:
    dr = mock.MagicMock()
    dr.engine            = engine
    dr.provider          = provider
    dr.planner_required  = planner_required
    dr.confidence        = confidence
    dr.decision_time_ms  = 1.0
    dr.reason            = f"engine={engine}"
    return dr


def _mock_plan(steps: int = 2, confidence: float = 0.80,
               requires_confirmation: bool = False) -> mock.MagicMock:
    p = mock.MagicMock()
    p.estimated_steps       = steps
    p.confidence            = confidence
    p.requires_confirmation = requires_confirmation
    p.goal                  = "test goal"
    p.summary               = "test summary"
    p.metadata              = {"mode": "test", "planning_time_ms": 5.0}
    p.estimated_duration    = 2.0
    return p


def _build_controller(**kwargs) -> AgentController:
    """Build AgentController with mocked subsystems."""
    intent_router      = mock.MagicMock()
    decision_router    = mock.MagicMock()
    provider_manager   = mock.MagicMock()
    autonomous_planner = mock.MagicMock()
    execution_monitor  = mock.MagicMock()
    memory             = mock.MagicMock()
    context_engine     = mock.MagicMock()

    intent_router.classify.return_value      = _mock_intent()
    decision_router.decide.return_value      = _mock_decision()
    provider_manager.select_provider.return_value = ("gemini", "best score")
    provider_manager.record_request.return_value  = None
    autonomous_planner.plan.return_value     = _mock_plan()
    memory.resolve_alias.return_value        = ("test", None)
    memory.get_preferences.return_value      = {}
    context_engine._context                  = None

    return AgentController(
        intent_router      = intent_router,
        decision_router    = decision_router,
        provider_manager   = provider_manager,
        autonomous_planner = autonomous_planner,
        execution_monitor  = execution_monitor,
        memory             = memory,
        context_engine     = context_engine,
        verbose            = False,
        **kwargs,
    )


def _build_request(text: str = "open chrome", **kwargs) -> AgentRequest:
    return AgentRequest(text=text, **kwargs)




def test_group_a_no_crash_guarantee():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP A — No-crash guarantee
    # ══════════════════════════════════════════════════════════════════════════════
    _section("A: No-crash guarantee")
    
    # AgentRequest empty text raises ValueError
    try:
        _ = AgentRequest(text="")
        _check("A01: empty text raises ValueError", False)
    except ValueError:
        _check("A01: empty text raises ValueError", True)
    
    # AgentRequest whitespace-only raises ValueError
    try:
        _ = AgentRequest(text="   ")
        _check("A02: whitespace text raises ValueError", False)
    except ValueError:
        _check("A02: whitespace text raises ValueError", True)
    
    # AgentController handle with runtime=None — no crash
    ac_a = _build_controller()
    req_a = _build_request("open chrome")
    try:
        resp_a = ac_a.handle(req_a, runtime=None)
        _check("A03: handle(runtime=None) -> no crash", isinstance(resp_a, AgentResponse))
    except Exception as e:
        _check("A03: handle(runtime=None) -> no crash", False, str(e))
    
    # Intent classification exception — returns error response
    ac_a2 = _build_controller()
    ac_a2._router.classify.side_effect = Exception("intent boom")
    try:
        resp_a2 = ac_a2.handle(_build_request("test"), runtime=None)
        _check("A04: intent exception -> error AgentResponse", not resp_a2.success)
    except Exception as e:
        _check("A04: intent exception -> no crash", False, str(e))
    
    # Decision routing exception — returns error response
    ac_a3 = _build_controller()
    ac_a3._decision.decide.side_effect = Exception("decision boom")
    try:
        resp_a3 = ac_a3.handle(_build_request("open notepad"), runtime=None)
        _check("A05: decision exception -> error AgentResponse", not resp_a3.success)
    except Exception as e:
        _check("A05: decision exception -> no crash", False, str(e))
    
    # Memory exception — degrades gracefully
    ac_a4 = _build_controller()
    ac_a4._memory.resolve_alias.side_effect = Exception("memory boom")
    try:
        resp_a4 = ac_a4.handle(_build_request("open my project"), runtime=None)
        _check("A06: memory exception -> graceful degradation", isinstance(resp_a4, AgentResponse))
    except Exception as e:
        _check("A06: memory exception -> no crash", False, str(e))
    
    # get_status() on fresh controller — no crash
    try:
        st_a = ac_a.get_status()
        _check("A07: get_status() no crash", isinstance(st_a, dict))
    except Exception as e:
        _check("A07: get_status() no crash", False, str(e))
    
    # get_metrics_report() on fresh controller
    try:
        mr_a = ac_a.get_metrics_report()
        _check("A08: get_metrics_report() no crash", isinstance(mr_a, dict))
    except Exception as e:
        _check("A08: get_metrics_report() no crash", False, str(e))
    
    


def test_group_b_agent_state():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP B — AgentState
    # ══════════════════════════════════════════════════════════════════════════════
    _section("B: AgentState")
    
    EXPECTED_STATES = {
        "idle", "thinking", "planning", "executing",
        "waiting_confirmation", "waiting_user",
        "completed", "failed", "cancelled",
    }
    actual_states = {s.value for s in AgentState}
    _check("B01: all 9 states defined", EXPECTED_STATES == actual_states, str(actual_states))
    
    # Terminal states
    _check("B02: COMPLETED is terminal", AgentState.COMPLETED.is_terminal())
    _check("B03: FAILED is terminal",    AgentState.FAILED.is_terminal())
    _check("B04: CANCELLED is terminal", AgentState.CANCELLED.is_terminal())
    
    # Non-terminal states
    for non_terminal in (AgentState.IDLE, AgentState.THINKING, AgentState.PLANNING,
                         AgentState.EXECUTING, AgentState.WAITING_CONFIRMATION,
                         AgentState.WAITING_USER):
        _check(f"B05: {non_terminal.value} is NOT terminal", not non_terminal.is_terminal())
    
    # String comparison (inherits from str)
    _check("B06: AgentState == str value",  AgentState.IDLE == "idle")
    _check("B07: AgentState.value is str",  isinstance(AgentState.THINKING.value, str))
    
    


def test_group_c_agent_request():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP C — AgentRequest
    # ══════════════════════════════════════════════════════════════════════════════
    _section("C: AgentRequest")
    
    EXPECTED_REQ_FIELDS = {
        "request_id", "text", "voice", "attachments",
        "timestamp", "source", "metadata",
    }
    actual_req_fields = {f.name for f in fields(AgentRequest)}
    _check("C01: all 7 fields present", EXPECTED_REQ_FIELDS == actual_req_fields,
           str(actual_req_fields))
    
    req_c = AgentRequest(text="open chrome")
    _check("C02: request_id auto-generated",   len(req_c.request_id) > 0)
    _check("C03: request_id is UUID-like",     "-" in req_c.request_id)
    _check("C04: voice default=False",         not req_c.voice)
    _check("C05: attachments default=[]",      req_c.attachments == [])
    _check("C06: timestamp > 0",              req_c.timestamp > 0)
    _check("C07: source default='cli'",        req_c.source == "cli")
    _check("C08: metadata default={}",         req_c.metadata == {})
    
    req_c2 = AgentRequest(text="test", voice=True, source="api",
                          metadata={"key": "val"}, attachments=["file.txt"])
    _check("C09: voice=True stored",           req_c2.voice)
    _check("C10: source='api' stored",         req_c2.source == "api")
    _check("C11: metadata stored",             req_c2.metadata == {"key": "val"})
    _check("C12: attachments stored",          req_c2.attachments == ["file.txt"])
    
    # to_dict()
    d_c = req_c.to_dict()
    for key in ("request_id", "text", "voice", "source", "timestamp", "attachments"):
        _check(f"C13: to_dict() has '{key}'", key in d_c)
    _check("C14: to_dict attachments is count", isinstance(d_c["attachments"], int))
    
    # Unique request IDs
    r1, r2 = AgentRequest(text="a"), AgentRequest(text="b")
    _check("C15: unique request IDs", r1.request_id != r2.request_id)
    
    


def test_group_d_agent_response():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP D — AgentResponse
    # ══════════════════════════════════════════════════════════════════════════════
    _section("D: AgentResponse")
    
    EXPECTED_RESP_FIELDS = {
        "success", "response", "intent", "decision", "provider",
        "plan", "execution_summary", "confidence", "duration", "metadata",
        "needs_clarification", "needs_confirmation", "state", "request_id",
        "memory_consulted", "context_consulted", "vision_used", "planner_used",
        "_full_engine_result",
        # Phase 7: Skill System
        "skill_name", "skill_used",
        # Phase 9: Cognitive Strategy Engine
        "cognitive_decision",
        # Phase 10A: Knowledge Engine
        "knowledge_package", "cognitive_feedback",
        # Phase 12: Reflection Engine
        "reflection_report",
    }
    actual_resp_fields = {f.name for f in fields(AgentResponse)}
    _check("D01: all 25 fields present",
           EXPECTED_RESP_FIELDS == actual_resp_fields, str(actual_resp_fields))
    
    resp_d = AgentResponse(success=True, response="Done.")
    _check("D02: success stored",               resp_d.success)
    _check("D03: response stored",              resp_d.response == "Done.")
    _check("D04: intent default=''",            resp_d.intent == "")
    _check("D05: decision default=''",          resp_d.decision == "")
    _check("D06: provider default=None",        resp_d.provider is None)
    _check("D07: plan default=None",            resp_d.plan is None)
    _check("D08: confidence default=0.0",       resp_d.confidence == 0.0)
    _check("D09: duration default=0.0",         resp_d.duration == 0.0)
    _check("D10: state default=COMPLETED",      resp_d.state == AgentState.COMPLETED)
    _check("D11: needs_clarification default=False", not resp_d.needs_clarification)
    _check("D12: needs_confirmation default=False",  not resp_d.needs_confirmation)
    _check("D13: memory_consulted default=False",    not resp_d.memory_consulted)
    _check("D14: context_consulted default=False",   not resp_d.context_consulted)
    _check("D15: vision_used default=False",          not resp_d.vision_used)
    _check("D16: planner_used default=False",         not resp_d.planner_used)
    
    # to_dict()
    d_d = resp_d.to_dict()
    for key in ("request_id", "success", "response", "intent", "decision",
                "provider", "confidence", "duration_ms", "state",
                "needs_clarification", "needs_confirmation",
                "memory_consulted", "context_consulted", "vision_used", "planner_used"):
        _check(f"D17: to_dict() has '{key}'", key in d_d)
    
    


def test_group_e_agent_metrics():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP E — AgentMetrics
    # ══════════════════════════════════════════════════════════════════════════════
    _section("E: AgentMetrics")
    
    m = AgentMetrics()
    _check("E01: total_requests=0",       m.total_requests == 0)
    _check("E02: success_rate=0.0",       m.success_rate == 0.0)
    _check("E03: avg_latency_s=0.0",      m.avg_latency_s == 0.0)
    _check("E04: avg_latency_ms=0.0",     m.avg_latency_ms == 0.0)
    _check("E05: provider_usage={}",       m.provider_usage == {})
    
    # _record_metrics via controller
    ac_e = _build_controller()
    req_e = _build_request("test request")
    ac_e.handle(req_e, runtime=None)
    
    me = ac_e.metrics
    _check("E06: total_requests=1 after handle",     me.total_requests == 1)
    _check("E07: successful_requests>=0",             me.successful_requests >= 0)
    _check("E08: avg_latency_s > 0 after handle",    me.avg_latency_s > 0)
    _check("E09: avg_latency_ms > 0 after handle",   me.avg_latency_ms > 0)
    
    # to_dict() includes all keys
    d_e = me.to_dict()
    for key in ("total_requests", "successful_requests", "failed_requests",
                "success_rate", "avg_latency_ms", "clarification_count",
                "confirmation_count", "planner_uses", "memory_uses",
                "context_uses", "vision_uses", "provider_usage"):
        _check(f"E10: metrics to_dict() has '{key}'", key in d_e)
    
    


def test_group_f_agent_controller_init():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP F — AgentController init
    # ══════════════════════════════════════════════════════════════════════════════
    _section("F: AgentController init")
    
    ac_f = _build_controller()
    
    _check("F01: is AgentController",            isinstance(ac_f, AgentController))
    _check("F02: initial state=IDLE",            ac_f.state == AgentState.IDLE)
    _check("F03: metrics initialised",           isinstance(ac_f.metrics, AgentMetrics))
    _check("F04: history starts empty",          len(ac_f.history) == 0)
    _check("F05: clarification_threshold set",   ac_f._clr_thr == CLARIFICATION_THRESHOLD)
    _check("F06: confirm_intents non-empty",     len(ac_f._confirm_intents) > 0)
    _check("F07: all destructive in confirm",
           _DESTRUCTIVE_INTENTS.issubset(ac_f._confirm_intents))
    
    # Custom threshold
    ac_f2 = _build_controller(clarification_threshold=0.99)
    _check("F08: custom threshold stored",       ac_f2._clr_thr == 0.99)
    
    # Custom confirmation intents
    custom_confirm = {"custom.delete", "custom.nuke"}
    ac_f3 = _build_controller(require_confirmation_for=custom_confirm)
    _check("F09: custom confirm intents stored",
           ac_f3._confirm_intents == custom_confirm)
    
    # Constants
    _check("F10: CLARIFICATION_THRESHOLD is float", isinstance(CLARIFICATION_THRESHOLD, float))
    _check("F11: REQUEST_HISTORY_SIZE==50",         REQUEST_HISTORY_SIZE == 50)
    _check("F12: METRICS_HISTORY_SIZE==200",        METRICS_HISTORY_SIZE == 200)
    
    


def test_group_g_handle_basic_success():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP G — handle() basic success path
    # ══════════════════════════════════════════════════════════════════════════════
    _section("G: handle() — simple request")
    
    ac_g = _build_controller()
    ac_g._router.classify.return_value    = _mock_intent("desktop.open", 0.92)
    ac_g._decision.decide.return_value   = _mock_decision("desktop", "none", False, 0.90)
    ac_g._pm.select_provider.return_value = ("gemini", "best")
    
    req_g = _build_request("open chrome")
    resp_g = ac_g.handle(req_g, runtime=None)
    
    _check("G01: returns AgentResponse",         isinstance(resp_g, AgentResponse))
    _check("G02: request_id matches",            resp_g.request_id == req_g.request_id)
    _check("G03: intent populated",              resp_g.intent == "desktop.open")
    _check("G04: decision populated",            resp_g.decision == "desktop")
    _check("G05: provider populated",            resp_g.provider == "gemini")
    _check("G06: confidence in [0,1]",           0.0 <= resp_g.confidence <= 1.0)
    _check("G07: duration > 0",                  resp_g.duration > 0)
    _check("G08: state is terminal",             resp_g.state.is_terminal())
    _check("G09: response is non-empty str",     len(resp_g.response) > 0)
    _check("G10: needs_clarification=False",     not resp_g.needs_clarification)
    _check("G11: needs_confirmation=False",      not resp_g.needs_confirmation)
    
    # history updated
    _check("G12: history has 1 entry", len(ac_g.history) == 1)
    
    # metrics updated
    _check("G13: metrics.total_requests==1", ac_g.metrics.total_requests == 1)
    
    


def test_group_h_clarification_gate_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP H — Clarification gate (triggers)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("H: Clarification gate — triggered")
    
    ac_h = _build_controller(clarification_threshold=0.50)
    
    # Low confidence + very short input (<=2 words)
    ac_h._router.classify.return_value = _mock_intent("unknown", 0.10)
    resp_h = ac_h.handle(_build_request("open it"), runtime=None)  # 2 words
    
    _check("H01: needs_clarification=True",  resp_h.needs_clarification)
    _check("H02: success=True (clr is ok)",  resp_h.success)
    _check("H03: state=WAITING_USER",        resp_h.state == AgentState.WAITING_USER)
    _check("H04: response contains ?",       "?" in resp_h.response or len(resp_h.response) > 5)
    _check("H05: intent still populated",   resp_h.intent == "unknown")
    
    # decision_router.decide should NOT be called when clarification triggers
    _check("H06: decision_router NOT called", not ac_h._decision.decide.called)
    
    # Various vague phrases (all <=2 words) produce a clarification question
    vague_phrases = [("it", 0.05), ("that", 0.10), ("fix", 0.15)]
    for phrase, conf in vague_phrases:
        ac_h2 = _build_controller(clarification_threshold=0.50)
        ac_h2._router.classify.return_value = _mock_intent("unknown", conf)
        resp_h2 = ac_h2.handle(_build_request(phrase), runtime=None)
        _check(f"H07: clr for '{phrase}'", resp_h2.needs_clarification)
    
    


def test_group_i_clarification_gate_not_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP I — Clarification gate (not triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("I: Clarification gate — not triggered")
    
    # High confidence — no clarification regardless of input length
    ac_i = _build_controller(clarification_threshold=0.50)
    ac_i._router.classify.return_value = _mock_intent("desktop.open", 0.95)
    resp_i = ac_i.handle(_build_request("open it"), runtime=None)
    _check("I01: high conf -> no clarification", not resp_i.needs_clarification)
    
    # Low confidence + exactly 3 words — NOT clarified (<=2 word threshold)
    ac_i3 = _build_controller(clarification_threshold=0.50)
    ac_i3._router.classify.return_value = _mock_intent("ambiguous", 0.10)
    ac_i3._decision.decide.return_value = _mock_decision()
    resp_i3 = ac_i3.handle(_build_request("describe my screen"), runtime=None)
    _check("I02b: 3-word low conf -> no clarification (<=2 threshold)",
           not resp_i3.needs_clarification)
    
    # Long input with low confidence — no clarification (>2 words)
    ac_i2 = _build_controller(clarification_threshold=0.50)
    ac_i2._router.classify.return_value = _mock_intent("unknown", 0.10)
    ac_i2._decision.decide.return_value = _mock_decision()
    resp_i2 = ac_i2.handle(_build_request("open the chrome browser please now"), runtime=None)
    _check("I02: long input low conf -> no clarification", not resp_i2.needs_clarification)
    
    


def test_group_j_confirmation_gate_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP J — Confirmation gate (triggers)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("J: Confirmation gate — triggered")
    
    for destructive_intent in _DESTRUCTIVE_INTENTS:
        ac_j = _build_controller()
        ac_j._router.classify.return_value   = _mock_intent(destructive_intent, 0.95)
        ac_j._decision.decide.return_value   = _mock_decision()
        resp_j = ac_j.handle(_build_request("delete all files"), runtime=None)
        _check(f"J01: {destructive_intent} -> needs_confirmation",
               resp_j.needs_confirmation)
        _check(f"J02: {destructive_intent} -> state=WAITING_CONFIRMATION",
               resp_j.state == AgentState.WAITING_CONFIRMATION)
        _check(f"J03: {destructive_intent} -> response has 'Confirm'",
               "onfirm" in resp_j.response or "?" in resp_j.response)
    
    


def test_group_k_confirmation_gate_not_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP K — Confirmation gate (not triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("K: Confirmation gate — not triggered")
    
    safe_intents = ["desktop.open", "browser.search", "knowledge.question", "vision.describe"]
    for safe in safe_intents:
        ac_k = _build_controller()
        ac_k._router.classify.return_value = _mock_intent(safe, 0.90)
        ac_k._decision.decide.return_value = _mock_decision()
        resp_k = ac_k.handle(_build_request("open chrome"), runtime=None)
        _check(f"K01: {safe} -> no confirmation needed", not resp_k.needs_confirmation)
    
    


def test_group_l_memory_consultation_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP L — Memory consultation (triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("L: Memory consultation — triggered")
    
    memory_trigger_phrases = [
        "open my project",
        "recall my email",
        "what did i work on last time",
        "remember my file location",
    ]
    for phrase in memory_trigger_phrases:
        ac_l = _build_controller()
        ac_l._router.classify.return_value  = _mock_intent("desktop.open", 0.85)
        ac_l._decision.decide.return_value  = _mock_decision()
        resp_l = ac_l.handle(_build_request(phrase), runtime=None)
        _check(f"L01: '{phrase[:30]}' -> memory_consulted",
               resp_l.memory_consulted, f"memory_consulted={resp_l.memory_consulted}")
        _check(f"L02: memory.resolve_alias was called",
               ac_l._memory.resolve_alias.called)
    
    


def test_group_m_memory_consultation_not_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP M — Memory consultation (not triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("M: Memory consultation — not triggered")
    
    no_memory_phrases = ["open chrome", "search the web", "take a screenshot"]
    for phrase in no_memory_phrases:
        ac_m = _build_controller()
        ac_m._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
        ac_m._decision.decide.return_value  = _mock_decision()
        resp_m = ac_m.handle(_build_request(phrase), runtime=None)
        _check(f"M01: '{phrase}' -> NOT memory_consulted",
               not resp_m.memory_consulted)
    
    


def test_group_n_context_consultation():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP N — Context consultation
    # ══════════════════════════════════════════════════════════════════════════════
    _section("N: Context consultation")
    
    # Context engine with a working resolve_references on _context attribute
    mock_ctx_base = mock.MagicMock()
    mock_ctx_base.resolve_references.return_value = "open the last app"
    
    ac_n = _build_controller()
    ac_n._ctx._context = mock_ctx_base
    ac_n._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_n._decision.decide.return_value  = _mock_decision()
    
    resp_n = ac_n.handle(_build_request("open it"), runtime=None)
    # context consulted when resolved differs from original
    _check("N01: context_consulted recorded",
           isinstance(resp_n.context_consulted, bool))
    
    # Context exception degrades gracefully
    ac_n2 = _build_controller()
    ac_n2._ctx._context = mock.MagicMock()
    ac_n2._ctx._context.resolve_references.side_effect = Exception("ctx boom")
    ac_n2._router.classify.return_value = _mock_intent("desktop.open", 0.90)
    ac_n2._decision.decide.return_value = _mock_decision()
    try:
        resp_n2 = ac_n2.handle(_build_request("open chrome"), runtime=None)
        _check("N02: context exception -> graceful", isinstance(resp_n2, AgentResponse))
    except Exception as e:
        _check("N02: context exception -> graceful", False, str(e))
    
    


def test_group_o_provider_selection():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP O — Provider selection
    # ══════════════════════════════════════════════════════════════════════════════
    _section("O: Provider selection")
    
    ac_o = _build_controller()
    ac_o._router.classify.return_value    = _mock_intent("desktop.open", 0.90)
    ac_o._decision.decide.return_value   = _mock_decision()
    ac_o._pm.select_provider.return_value = ("nvidia", "best coding score")
    
    resp_o = ac_o.handle(_build_request("open notepad"), runtime=None)
    _check("O01: provider in response",          resp_o.provider == "nvidia")
    _check("O02: pm.select_provider was called", ac_o._pm.select_provider.called)
    
    # Provider selection failure — degrades gracefully
    ac_o2 = _build_controller()
    ac_o2._pm.select_provider.side_effect = Exception("pm boom")
    ac_o2._router.classify.return_value   = _mock_intent("desktop.open", 0.90)
    ac_o2._decision.decide.return_value   = _mock_decision()
    try:
        resp_o2 = ac_o2.handle(_build_request("open notepad"), runtime=None)
        _check("O03: pm exception -> graceful", isinstance(resp_o2, AgentResponse))
    except Exception as e:
        _check("O03: pm exception -> no crash", False, str(e))
    
    # _intent_to_task mapping
    _check("O04: coding -> coding task",        AgentController._intent_to_task("coding") == "coding")
    _check("O05: vision.describe -> vision",    AgentController._intent_to_task("vision.describe") == "vision")
    _check("O06: planning -> planning",         AgentController._intent_to_task("planning") == "planning")
    _check("O07: unknown -> general",           AgentController._intent_to_task("xyz.unknown") == "general")
    _check("O08: context.summarize -> summar",  AgentController._intent_to_task("context.summarize") == "summarization")
    _check("O09: coding.debug -> coding",       AgentController._intent_to_task("coding.debug") == "coding")
    _check("O10: reasoning -> reasoning",       AgentController._intent_to_task("reasoning") == "reasoning")
    
    


def test_group_p_planning_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP P — Planning decision (triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("P: Planning — triggered")
    
    for planning_intent in list(_PLANNING_INTENTS)[:4]:
        ac_p = _build_controller()
        ac_p._router.classify.return_value    = _mock_intent(planning_intent, 0.90)
        ac_p._decision.decide.return_value   = _mock_decision(planner_required=True)
        ac_p._planner.plan.return_value      = _mock_plan(steps=3)
        resp_p = ac_p.handle(_build_request("prepare dev environment"), runtime=None)
        _check(f"P01: {planning_intent} -> planner called",
               ac_p._planner.plan.called)
    
    # planner_required=True from decision also triggers
    ac_p2 = _build_controller()
    ac_p2._router.classify.return_value    = _mock_intent("desktop.open", 0.90)
    ac_p2._decision.decide.return_value   = _mock_decision(planner_required=True)
    resp_p2 = ac_p2.handle(_build_request("setup my dev environment"), runtime=None)
    _check("P02: planner_required=True -> planner called", ac_p2._planner.plan.called)
    
    


def test_group_q_planning_not_triggered():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP Q — Planning decision (not triggered)
    # ══════════════════════════════════════════════════════════════════════════════
    _section("Q: Planning — not triggered")
    
    simple_intents = ["desktop.open", "browser.navigate", "screenshot.take"]
    for intent in simple_intents:
        ac_q = _build_controller()
        ac_q._router.classify.return_value  = _mock_intent(intent, 0.90)
        ac_q._decision.decide.return_value  = _mock_decision(planner_required=False)
        resp_q = ac_q.handle(_build_request("open chrome"), runtime=None)
        _check(f"Q01: {intent} planner_required=False -> planner NOT called",
               not ac_q._planner.plan.called)
    
    


def test_group_r_vision_flag():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP R — Vision flag
    # ══════════════════════════════════════════════════════════════════════════════
    _section("R: Vision flag")
    
    for vision_intent in list(_VISION_INTENTS)[:3]:
        ac_r = _build_controller()
        ac_r._router.classify.return_value   = _mock_intent(vision_intent, 0.90)
        ac_r._decision.decide.return_value   = _mock_decision()
        resp_r = ac_r.handle(_build_request("describe my screen"), runtime=None)
        _check(f"R01: {vision_intent} -> vision_used=True", resp_r.vision_used)
    
    # Non-vision intent — vision NOT used
    ac_r2 = _build_controller()
    ac_r2._router.classify.return_value   = _mock_intent("desktop.open", 0.90)
    ac_r2._decision.decide.return_value   = _mock_decision()
    resp_r2 = ac_r2.handle(_build_request("open chrome"), runtime=None)
    _check("R02: desktop.open -> vision_used=False", not resp_r2.vision_used)
    
    


def test_group_s_metrics_accumulation():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP S — Metrics accumulation
    # ══════════════════════════════════════════════════════════════════════════════
    _section("S: Metrics accumulation")
    
    ac_s = _build_controller()
    ac_s._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_s._decision.decide.return_value  = _mock_decision()
    
    for i in range(5):
        ac_s.handle(_build_request(f"open app {i}"), runtime=None)
    
    _check("S01: total_requests=5",            ac_s.metrics.total_requests == 5)
    _check("S02: history has 5 entries",       len(ac_s.history) == 5)
    _check("S03: avg_latency_s >= 0",          ac_s.metrics.avg_latency_s >= 0)
    _check("S04: success_rate in [0,1]",       0.0 <= ac_s.metrics.success_rate <= 1.0)
    
    # Vision metric increments
    ac_s2 = _build_controller()
    ac_s2._router.classify.return_value  = _mock_intent("vision.describe", 0.90)
    ac_s2._decision.decide.return_value  = _mock_decision()
    for _ in range(3):
        ac_s2.handle(_build_request("describe screen"), runtime=None)
    _check("S05: vision_uses=3 after 3 vision requests",
           ac_s2.metrics.vision_uses == 3)
    
    # Planner metric increments
    ac_s3 = _build_controller()
    ac_s3._router.classify.return_value  = _mock_intent("coding", 0.90)
    ac_s3._decision.decide.return_value  = _mock_decision(planner_required=True)
    ac_s3._planner.plan.return_value     = _mock_plan(steps=2)
    for _ in range(2):
        ac_s3.handle(_build_request("write code"), runtime=None)
    _check("S06: planner_uses=2 after 2 planning requests",
           ac_s3.metrics.planner_uses == 2)
    
    


def test_group_t_state_transitions():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP T — State transitions
    # ══════════════════════════════════════════════════════════════════════════════
    _section("T: State transitions")
    
    state_log: list = []
    
    ac_t = _build_controller()
    ac_t._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_t._decision.decide.return_value  = _mock_decision()
    
    original_set_state = ac_t._set_state
    visited_states: list = []
    
    def _track_state(s):
        visited_states.append(s)
        original_set_state(s)
    
    ac_t._set_state = _track_state
    ac_t.handle(_build_request("open chrome"), runtime=None)
    
    _check("T01: THINKING entered",    AgentState.THINKING in visited_states)
    _check("T02: EXECUTING entered",   AgentState.EXECUTING in visited_states)
    _check("T03: IDLE reached at end", ac_t.state == AgentState.IDLE)
    
    # Error path ends in IDLE (via _finalize -> _set_state(IDLE))
    ac_t2 = _build_controller()
    ac_t2._router.classify.side_effect = Exception("boom")
    ac_t2.handle(_build_request("test"), runtime=None)
    _check("T04: error path ends in IDLE", ac_t2.state == AgentState.IDLE)
    
    # Clarification path
    ac_t3 = _build_controller(clarification_threshold=0.99)
    ac_t3._router.classify.return_value = _mock_intent("unknown", 0.01)
    ac_t3.handle(_build_request("it"), runtime=None)
    _check("T05: clarification path ends in IDLE", ac_t3.state == AgentState.IDLE)
    
    


def test_group_u_get_status():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP U — get_status()
    # ══════════════════════════════════════════════════════════════════════════════
    _section("U: get_status()")
    
    ac_u = _build_controller()
    ac_u._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_u._decision.decide.return_value  = _mock_decision()
    ac_u.handle(_build_request("open chrome"), runtime=None)
    
    st_u = ac_u.get_status()
    EXPECTED_STATUS_KEYS = {
        "state", "total_requests", "success_rate", "avg_latency_ms",
        "planner_uses", "memory_uses", "context_uses", "vision_uses",
        "provider_usage", "recent_intents", "recent_success",
    }
    _check("U01: all expected keys present",
           EXPECTED_STATUS_KEYS == set(st_u.keys()), str(set(st_u.keys())))
    _check("U02: state='idle'",              st_u["state"] == "idle")
    _check("U03: total_requests=1",          st_u["total_requests"] == 1)
    _check("U04: success_rate in [0,1]",     0.0 <= st_u["success_rate"] <= 1.0)
    _check("U05: avg_latency_ms >= 0",       st_u["avg_latency_ms"] >= 0)
    _check("U06: recent_intents is list",    isinstance(st_u["recent_intents"], list))
    _check("U07: recent_intents has entry",  len(st_u["recent_intents"]) >= 1)
    
    # Fresh controller
    st_fresh = _build_controller().get_status()
    _check("U08: fresh state='idle'",        st_fresh["state"] == "idle")
    _check("U09: fresh total_requests=0",    st_fresh["total_requests"] == 0)
    
    


def test_group_v_get_metrics_report():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP V — get_metrics_report()
    # ══════════════════════════════════════════════════════════════════════════════
    _section("V: get_metrics_report()")
    
    ac_v = _build_controller()
    ac_v._pm.select_provider.return_value = ("gemini", "best")
    ac_v._router.classify.return_value    = _mock_intent("desktop.open", 0.90)
    ac_v._decision.decide.return_value   = _mock_decision()
    for _ in range(3):
        ac_v.handle(_build_request("open chrome"), runtime=None)
    
    report_v = ac_v.get_metrics_report()
    EXPECTED_METRIC_KEYS = {
        "total_requests", "successful_requests", "failed_requests", "success_rate",
        "avg_latency_ms", "clarification_count", "confirmation_count",
        "planner_uses", "memory_uses", "context_uses", "vision_uses", "provider_usage",
        # Agent Mode (Phase 8)
        "active_goal", "completed_goals", "cancelled_goals", "replans",
        "iterations", "avg_steps_per_goal", "avg_goal_duration_s",
        # Skill System (Phase 7)
        "skill_uses", "skill_failures",
    }
    _check("V01: all metric keys present",
           EXPECTED_METRIC_KEYS.issubset(set(report_v.keys())), str(set(report_v.keys())))
    _check("V02: total_requests=3",         report_v["total_requests"] == 3)
    _check("V03: success_rate is str %",    "%" in report_v["success_rate"])
    _check("V04: provider_usage is dict",   isinstance(report_v["provider_usage"], dict))
    
    # After vision requests, vision_uses > 0
    ac_v2 = _build_controller()
    ac_v2._router.classify.return_value  = _mock_intent("vision.describe", 0.90)
    ac_v2._decision.decide.return_value  = _mock_decision()
    ac_v2.handle(_build_request("describe screen"), runtime=None)
    r_v2 = ac_v2.get_metrics_report()
    _check("V05: vision_uses=1 in report", r_v2["vision_uses"] == 1)
    
    


def test_group_w_history_deque():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP W — History deque
    # ══════════════════════════════════════════════════════════════════════════════
    _section("W: History deque")
    
    ac_w = _build_controller()
    ac_w._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_w._decision.decide.return_value  = _mock_decision()
    
    for i in range(REQUEST_HISTORY_SIZE + 5):
        ac_w.handle(_build_request(f"open app {i}"), runtime=None)
    
    _check("W01: history capped at REQUEST_HISTORY_SIZE",
           len(ac_w.history) == REQUEST_HISTORY_SIZE, str(len(ac_w.history)))
    
    # get copy — mutation doesn't affect original
    hist_copy = ac_w.history
    hist_copy.pop()
    _check("W02: history returns a copy",
           len(ac_w.history) == REQUEST_HISTORY_SIZE)
    
    # All entries are AgentResponse
    _check("W03: all history entries are AgentResponse",
           all(isinstance(r, AgentResponse) for r in ac_w.history))
    
    


def test_group_x_composite_confidence():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP X — _composite_confidence
    # ══════════════════════════════════════════════════════════════════════════════
    _section("X: _composite_confidence")
    
    ir_x = _mock_intent("test", confidence=0.80)
    dr_x = _mock_decision(confidence=0.60)
    plan_x = _mock_plan(confidence=0.70)
    
    conf_x = AgentController._composite_confidence(ir_x, dr_x, plan_x)
    # 0.80*0.50 + 0.60*0.30 + 0.70*0.20 = 0.40 + 0.18 + 0.14 = 0.72
    expected_x = round(0.80 * 0.50 + 0.60 * 0.30 + 0.70 * 0.20, 4)
    _check("X01: composite confidence formula correct",
           abs(conf_x - expected_x) < 0.001, f"got={conf_x}, expected={expected_x}")
    _check("X02: confidence in [0,1]", 0.0 <= conf_x <= 1.0)
    
    # No plan uses 0.70 as default plan confidence
    conf_x2 = AgentController._composite_confidence(ir_x, dr_x, None)
    expected_x2 = round(0.80 * 0.50 + 0.60 * 0.30 + 0.70 * 0.20, 4)
    _check("X03: no plan uses 0.70 default",
           abs(conf_x2 - expected_x2) < 0.001, f"got={conf_x2}")
    
    


def test_group_y_intent_to_task_mapping():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP Y — _intent_to_task
    # ══════════════════════════════════════════════════════════════════════════════
    _section("Y: _intent_to_task mapping")
    
    mappings = [
        ("coding",             "coding"),
        ("coding.debug",       "coding"),
        ("coding.generate",    "coding"),
        ("coding.refactor",    "coding"),
        ("coding.review",      "coding"),
        ("vision.describe",    "vision"),
        ("vision.find",        "vision"),
        ("vision.click",       "vision"),
        ("vision.ocr",         "vision"),
        ("planning",           "planning"),
        ("reasoning",          "reasoning"),
        ("knowledge.question", "reasoning"),
        ("context.summarize",  "summarization"),
        ("context.query",      "conversation"),
        ("conversation",       "conversation"),
        ("desktop.open",       "general"),
        ("browser.search",     "general"),
        ("totally.unknown",    "general"),
    ]
    for intent, expected_task in mappings:
        result = AgentController._intent_to_task(intent)
        _check(f"Y01: {intent} -> {expected_task}", result == expected_task,
               f"got={result}")
    
    


def test_group_z_runtime_integration():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP Z — Runtime integration
    # ══════════════════════════════════════════════════════════════════════════════
    _section("Z: Runtime integration — ORBITRuntime")
    
    with mock.patch("modules.task_automation.TaskAutomationEngine"):
        import main as _main
    
    rt = _main.ORBITRuntime(debug=False)
    
    _check("Z01: has .agent_controller",
           hasattr(rt, "agent_controller"))
    _check("Z02: is AgentController",
           isinstance(rt.agent_controller, AgentController))
    _check("Z03: state starts IDLE",
           rt.agent_controller.state == AgentState.IDLE)
    _check("Z04: subsystems wired",
           rt.agent_controller._router   is rt.router)
    _check("Z05: decision router wired",
           rt.agent_controller._decision is rt.decision_router)
    _check("Z06: provider manager wired",
           rt.agent_controller._pm       is rt.provider_manager)
    _check("Z07: planner wired",
           rt.agent_controller._planner  is rt.autonomous_planner)
    _check("Z08: monitor wired",
           rt.agent_controller._monitor  is rt.execution_monitor)
    _check("Z09: memory wired",
           rt.agent_controller._memory   is rt.memory)
    _check("Z10: context engine wired",
           rt.agent_controller._ctx      is rt.context_engine)
    
    # Existing attributes all intact
    for attr in ["router", "decision_router", "autonomous_planner",
                 "execution_monitor", "provider_manager", "plan_history",
                 "llm", "parser", "engine"]:
        _check(f"Z11: rt.{attr} still accessible", hasattr(rt, attr))
    
    # handle() via runtime (no external runtime to avoid network calls)
    req_z = AgentRequest(text="open chrome", source="test")
    try:
        resp_z = rt.agent_controller.handle(req_z, runtime=None)
        _check("Z12: handle() via runtime no crash", isinstance(resp_z, AgentResponse))
        _check("Z13: response has intent",            len(resp_z.intent) > 0)
    except Exception as e:
        _check("Z12: handle() via runtime no crash", False, str(e))
        _check("Z13: response has intent", False)
    
    


def test_group_aa_regression():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP AA — Regression
    # ══════════════════════════════════════════════════════════════════════════════
    _section("AA: Regression — all previous pipeline components unaffected")
    
    from core.intent_router      import IntentRouter
    from core.decision_router    import DecisionRouter
    from core.autonomous_planner import AutonomousPlanner, ExecutionPlan
    from core.execution_monitor  import ExecutionMonitor, RetryPolicy
    from core.provider_manager   import ProviderManager
    
    # Directly instantiate all previous brain components
    ir_aa  = IntentRouter()
    dr_aa  = DecisionRouter()
    ap_aa  = AutonomousPlanner()
    em_aa  = ExecutionMonitor(retry_policy=RetryPolicy(max_retries=2))
    pm_aa  = ProviderManager(llm_engine=None)
    
    test_cases = [
        ("open chrome",     "desktop.open"),
        ("search AI news",  "browser.search"),
        ("describe screen", "vision.describe"),
        ("what is python",  "knowledge.question"),
    ]
    for cmd, exp_intent in test_cases:
        ir_r = ir_aa.classify(cmd)
        _check(f"AA01: '{cmd}' intent={exp_intent}", ir_r.intent == exp_intent, ir_r.intent)
        dr_r = dr_aa.decide(ir_r)
        _check(f"AA02: '{cmd}' decision no crash", hasattr(dr_r, "engine"))
        plan_r = ap_aa.plan(cmd, ir_r, dr_r)
        _check(f"AA03: '{cmd}' plan is ExecutionPlan", isinstance(plan_r, ExecutionPlan))
    
    # AgentController does NOT alter any previous pipeline component
    ac_aa = _build_controller()
    for cmd, exp_intent in test_cases:
        ir_r = ir_aa.classify(cmd)
        ac_aa.handle(AgentRequest(text=cmd), runtime=None)
        ir_r2 = ir_aa.classify(cmd)
        _check(f"AA04: '{cmd}' IntentRouter unaffected by AgentController",
               ir_r.intent == ir_r2.intent)
    
    


def test_group_ab_performance():
    _ac_warm = _build_controller()
    _ac_warm.handle(_build_request("open chrome"), runtime=None)
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP AB — Performance
    # ══════════════════════════════════════════════════════════════════════════════
    _section("AB: Performance")
    
    ac_ab = _build_controller()
    ac_ab._router.classify.return_value  = _mock_intent("desktop.open", 0.90)
    ac_ab._decision.decide.return_value  = _mock_decision()
    
    # Single request < 40ms
    for i in range(20):
        t0 = time.perf_counter()
        ac_ab.handle(_build_request("open chrome"), runtime=None)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        _check(f"AB01: handle() < 40ms ({elapsed_ms:.1f}ms)", elapsed_ms < 40.0)
    
    # 100 consecutive requests total time < 2000ms
    t0 = time.perf_counter()
    for i in range(100):
        ac_ab.handle(_build_request(f"open app {i}"), runtime=None)
    total_ms = (time.perf_counter() - t0) * 1000
    avg_ms   = total_ms / 100
    _check(f"AB02: 100 requests < 2000ms ({total_ms:.0f}ms)", total_ms < 2000.0)
    _check(f"AB03: avg < 20ms per request ({avg_ms:.2f}ms)",  avg_ms < 20.0)
    
    


def test_group_ac_error_path():
    # ══════════════════════════════════════════════════════════════════════════════
    # GROUP AC — Error path
    # ══════════════════════════════════════════════════════════════════════════════
    _section("AC: Error path — _error_response")
    
    ac_ac = _build_controller()
    ac_ac._router.classify.side_effect = RuntimeError("forced error")
    resp_ac = ac_ac.handle(_build_request("crash me"), runtime=None)
    
    _check("AC01: success=False on error",        not resp_ac.success)
    _check("AC02: state=FAILED",                  resp_ac.state == AgentState.FAILED)
    _check("AC03: response contains error info",  len(resp_ac.response) > 0)
    _check("AC04: controller returns to IDLE",    ac_ac.state == AgentState.IDLE)
    _check("AC05: failure recorded in metrics",   ac_ac.metrics.failed_requests == 1)
    _check("AC06: history has the error entry",   len(ac_ac.history) == 1)
    _check("AC07: error entry success=False",     not ac_ac.history[0].success)
    
    


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v", "--tb=short"]))
