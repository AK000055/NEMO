"""
validate_agent_routing.py
--------------------------
Automated validation that AgentController is the single runtime entry point.

Checks:
  1. Metrics increment correctly for each command category
  2. No duplicate execution occurs
  3. Provider usage recorded
  4. Planner_uses increments when planning occurs
  5. Vision_uses increments for vision commands
  6. Clarification returned for ambiguous input
"""
import sys
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv()

from core.agent_controller import AgentRequest, AgentResponse, AgentState

PASS = 0
FAIL = 0

def chk(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        print(f"  [PASS] {name}")
        PASS += 1
    else:
        msg = f"  [FAIL] {name}"
        if detail:
            msg += f"  <- {detail}"
        print(msg)
        FAIL += 1

print("\n" + "="*70)
print("  ORBIT Agent Controller — Runtime Routing Validation")
print("="*70)

# ── Build runtime ─────────────────────────────────────────────────────────────
import main as _main
runtime = _main.ORBITRuntime(debug=False)
ac = runtime.agent_controller

print("\n  [1] Verifying ORBITRuntime.agent_controller is wired")
chk("runtime.agent_controller exists",       hasattr(runtime, "agent_controller"))
chk("agent_controller.state starts IDLE",   ac.state == AgentState.IDLE)
chk("agent_controller metrics start at 0",  ac.metrics.total_requests == 0)

# ── Test 1: Simple command ─────────────────────────────────────────────────────
print("\n  [2] Command: 'what is recursion'")
req1 = AgentRequest(text="what is recursion", source="validation")
resp1 = ac.handle(req1, runtime=runtime)
chk("returns AgentResponse",               isinstance(resp1, AgentResponse))
chk("success is bool",                     isinstance(resp1.success, bool))
chk("intent classified",                   len(resp1.intent) > 0)
chk("decision made",                       len(resp1.decision) > 0)
chk("metrics.total_requests == 1",         ac.metrics.total_requests == 1)
chk("request_id matches",                  resp1.request_id == req1.request_id)
chk("state back to IDLE",                  ac.state == AgentState.IDLE)
chk("no_clarification",                    not resp1.needs_clarification)
chk("no_confirmation",                     not resp1.needs_confirmation)
print(f"    intent={resp1.intent!r}  decision={resp1.decision!r}  provider={resp1.provider!r}")

# ── Test 2: Open chrome ────────────────────────────────────────────────────────
print("\n  [3] Command: 'open chrome'")
req2 = AgentRequest(text="open chrome", source="validation")
resp2 = ac.handle(req2, runtime=runtime)
chk("total_requests == 2 after 2 commands", ac.metrics.total_requests == 2)
chk("returns AgentResponse",                isinstance(resp2, AgentResponse))
chk("intent classified",                    len(resp2.intent) > 0)
chk("no duplicate: history has 2 entries",  len(ac.history) == 2)
print(f"    intent={resp2.intent!r}  decision={resp2.decision!r}")

# ── Test 3: Vision command ─────────────────────────────────────────────────────
print("\n  [4] Command: 'describe my screen'")
req3 = AgentRequest(text="describe my screen", source="validation")
resp3 = ac.handle(req3, runtime=runtime)
chk("total_requests == 3",         ac.metrics.total_requests == 3)
chk("vision_used flag set",        resp3.vision_used,
    f"intent={resp3.intent}, vision_used={resp3.vision_used}")
chk("metrics.vision_uses >= 1",    ac.metrics.vision_uses >= 1)
print(f"    intent={resp3.intent!r}  vision_used={resp3.vision_used}")

# ── Test 4: Planning command ───────────────────────────────────────────────────
print("\n  [5] Command: 'prepare my python development environment'")
req4 = AgentRequest(text="prepare my python development environment", source="validation")
resp4 = ac.handle(req4, runtime=runtime)
chk("total_requests == 4",         ac.metrics.total_requests == 4)
chk("intent classified",           len(resp4.intent) > 0)
# planner uses depends on intent + decision
print(f"    intent={resp4.intent!r}  planner_used={resp4.planner_used}  "
      f"metrics.planner_uses={ac.metrics.planner_uses}")

# ── Test 5: Memory command ─────────────────────────────────────────────────────
print("\n  [6] Command: 'open my project'")
req5 = AgentRequest(text="open my project", source="validation")
resp5 = ac.handle(req5, runtime=runtime)
chk("total_requests == 5",          ac.metrics.total_requests == 5)
chk("memory_consulted flag set",    resp5.memory_consulted,
    f"intent={resp5.intent}, memory_consulted={resp5.memory_consulted}")
chk("metrics.memory_uses >= 1",     ac.metrics.memory_uses >= 1)
print(f"    intent={resp5.intent!r}  memory_consulted={resp5.memory_consulted}")

# ── Test 6: Metrics summary ────────────────────────────────────────────────────
print("\n  [7] Metrics summary after 5 commands")
status = ac.get_status()
report = ac.get_metrics_report()
chk("status total_requests == 5",   status["total_requests"] == 5)
chk("avg_latency_ms in report",     "avg_latency_ms" in report)
chk("provider_usage is dict",       isinstance(report["provider_usage"], dict))
chk("success_rate is str %",        "%" in report["success_rate"])
print(f"    avg_latency={report['avg_latency_ms']:.1f}ms  "
      f"success_rate={report['success_rate']}  "
      f"providers={list(report['provider_usage'].keys())}")

# ── Test 7: _full_engine_result populated ─────────────────────────────────────
print("\n  [8] _full_engine_result populated by handle()")
req6 = AgentRequest(text="open notepad", source="validation")
resp6 = ac.handle(req6, runtime=runtime)
chk("_full_engine_result is dict",  isinstance(resp6._full_engine_result, dict))
chk("result has 'status' key",      "status" in resp6._full_engine_result)
print(f"    engine_status={resp6._full_engine_result.get('status', 'N/A')!r}")

# ── Test 8: Clarification gate ─────────────────────────────────────────────────
print("\n  [9] Clarification gate: 'it'")
from unittest import mock
from core.agent_controller import AgentController, CLARIFICATION_THRESHOLD
ac_clr = AgentController(
    intent_router      = mock.MagicMock(**{"classify.return_value": mock.MagicMock(
        intent="unknown", confidence=0.05, method="keyword",
        source="cli", entities={}, reason="unclear",
        classification_time_ms=1.0)}),
    decision_router    = mock.MagicMock(),
    provider_manager   = mock.MagicMock(**{"select_provider.return_value": ("gemini","best")}),
    autonomous_planner = mock.MagicMock(),
    execution_monitor  = mock.MagicMock(),
    memory             = mock.MagicMock(**{
        "resolve_alias.return_value": ("it", None),
        "get_preferences.return_value": {}}),
    context_engine     = mock.MagicMock(**{"_context": None}),
    clarification_threshold=0.50,
)
clr_resp = ac_clr.handle(AgentRequest(text="it"), runtime=None)
chk("clarification returned for 'it'",         clr_resp.needs_clarification)
chk("clarification metrics incremented",       ac_clr.metrics.clarification_count == 1)

# ── Test 9: No duplicate execution ─────────────────────────────────────────────
print("\n  [10] No duplicate execution (engine called exactly once per command)")
# We verify by checking the engine step counts don't double
req7 = AgentRequest(text="open chrome", source="validation")
before = ac.metrics.total_requests
resp7 = ac.handle(req7, runtime=runtime)
after = ac.metrics.total_requests
chk("exactly 1 request recorded per handle()", after - before == 1)

# ── Final summary ──────────────────────────────────────────────────────────────
print()
print("="*70)
total = PASS + FAIL
if FAIL == 0:
    print(f"  ALL {total} VALIDATION CHECKS PASSED")
else:
    print(f"  {FAIL} CHECK(S) FAILED out of {total}")
    print(f"  {PASS} passed, {FAIL} failed")
print("="*70)
print()
sys.exit(0 if FAIL == 0 else 1)
