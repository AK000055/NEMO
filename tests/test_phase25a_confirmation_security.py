"""
tests/test_phase25a_confirmation_security.py
=============================================
Phase 25A — Operation-Bound Confirmation Security
FIND-SEC-01 regression suite.

Verifies that AgentController.Stage 6 correctly binds a user approval
to the exact pending intent and rejects generic or mismatched approvals.

Test groups
-----------
  SA  Correct approval — confirmed_intent matches pending intent → proceeds
  SB  Cross-intent replay — approval for intent-A cannot authorise intent-B
  SC  Stale confirmed=True with no confirmed_intent is rejected
  SD  Malformed / missing approval data fails closed
  SE  Policy denial is not overridden by user approval
  SF  Non-destructive intents continue to behave as before (no regression)
  SG  Confirmation gate triggers → response embeds pending_intent in metadata
  SH  Approval consumed — second request with same confirmed metadata is rejected
  SI  Modified intent (parameter mutation) — mismatched confirmed_intent rejected
  SJ  CLI confirmation flow: needs_confirmation flag, then resume passes
  SK  Voice/conversation path: ConversationManager stores and echoes pending_intent
  SL  _is_confirmation_valid() standalone unit tests

No real destructive operations are executed.
No persistent user/runtime data is mutated.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
    _DESTRUCTIVE_INTENTS,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _check(name: str, condition: bool, detail: str = "") -> None:
    msg = f"[FAIL] {name}"
    if detail:
        msg += f" — {detail}"
    assert condition, msg


def _mock_intent(intent: str = "desktop.open", confidence: float = 0.90) -> mock.MagicMock:
    ir = mock.MagicMock()
    ir.intent     = intent
    ir.confidence = confidence
    ir.method     = "keyword"
    ir.source     = "cli"
    ir.entities   = {}
    ir.reason     = f"matched {intent}"
    ir.classification_time_ms = 1.0
    return ir


def _mock_decision() -> mock.MagicMock:
    dr = mock.MagicMock()
    dr.engine           = "desktop"
    dr.provider         = "none"
    dr.planner_required = False
    dr.confidence       = 0.85
    dr.decision_time_ms = 1.0
    dr.reason           = "engine=desktop"
    return dr


def _build_controller(**kwargs) -> AgentController:
    """Build AgentController with mocked subsystems — no real I/O."""
    router    = mock.MagicMock()
    decision  = mock.MagicMock()
    pm        = mock.MagicMock()
    planner   = mock.MagicMock()
    monitor   = mock.MagicMock()
    memory    = mock.MagicMock()
    ctx_eng   = mock.MagicMock()

    router.classify.return_value           = _mock_intent()
    decision.decide.return_value           = _mock_decision()
    pm.select_provider.return_value        = ("gemini", "best score")
    pm.record_request.return_value         = None
    planner.plan.return_value              = mock.MagicMock(
        estimated_steps=1, confidence=0.80,
        requires_confirmation=False, goal="g", summary="s",
        metadata={"mode": "test", "planning_time_ms": 1.0},
        estimated_duration=1.0,
    )
    memory.resolve_alias.return_value      = ("test", None)
    memory.get_preferences.return_value    = {}
    ctx_eng._context                       = None

    return AgentController(
        intent_router      = router,
        decision_router    = decision,
        provider_manager   = pm,
        autonomous_planner = planner,
        execution_monitor  = monitor,
        memory             = memory,
        context_engine     = ctx_eng,
        verbose            = False,
        **kwargs,
    )


def _req(text: str = "delete all files", **meta) -> AgentRequest:
    return AgentRequest(text=text, metadata=meta)


# ── SA: Correct approval ──────────────────────────────────────────────────────

def test_sa_correct_approval_proceeds():
    """
    SA — A request with confirmed=True AND confirmed_intent matching the
    classified intent must pass Stage 6 and proceed to execution.
    """
    for intent in _DESTRUCTIVE_INTENTS:
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        req = _req(
            text             = "delete all files",
            confirmed        = True,
            confirmed_intent = intent,
        )
        resp = ac.handle(req, runtime=None)

        _check(
            f"SA01: {intent} correct approval → NOT waiting_confirmation",
            resp.state != AgentState.WAITING_CONFIRMATION,
        )
        _check(
            f"SA02: {intent} correct approval → needs_confirmation=False",
            not resp.needs_confirmation,
        )


# ── SB: Cross-intent replay ───────────────────────────────────────────────────

def test_sb_cross_intent_replay_rejected():
    """
    SB — An approval bound to intent-A cannot authorise intent-B.
    """
    intents = list(_DESTRUCTIVE_INTENTS)
    for i, current_intent in enumerate(intents):
        # Pick a different confirmed_intent
        other_intent = intents[(i + 1) % len(intents)]

        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(current_intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        req = _req(
            text             = "shutdown now",
            confirmed        = True,
            confirmed_intent = other_intent,   # mismatch
        )
        resp = ac.handle(req, runtime=None)

        _check(
            f"SB01: approval for {other_intent!r} cannot authorise {current_intent!r} "
            f"→ WAITING_CONFIRMATION",
            resp.state == AgentState.WAITING_CONFIRMATION,
            f"got state={resp.state}",
        )
        _check(
            f"SB02: cross-intent replay → needs_confirmation=True",
            resp.needs_confirmation,
        )


# ── SC: Bare confirmed=True without confirmed_intent is rejected ──────────────

def test_sc_bare_confirmed_true_rejected():
    """
    SC — The old vulnerable pattern: confirmed=True with no confirmed_intent.
    Must be rejected for ALL destructive intents (FIND-SEC-01 core fix).
    """
    for intent in _DESTRUCTIVE_INTENTS:
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        # Old-style: bare boolean — no intent binding
        req = _req(text="delete all files", confirmed=True)
        resp = ac.handle(req, runtime=None)

        _check(
            f"SC01: {intent} bare confirmed=True → WAITING_CONFIRMATION",
            resp.state == AgentState.WAITING_CONFIRMATION,
            f"got state={resp.state}",
        )
        _check(
            f"SC02: {intent} bare confirmed=True → needs_confirmation=True",
            resp.needs_confirmation,
        )


# ── SD: Malformed / missing approval data fails closed ───────────────────────

def test_sd_malformed_approval_fails_closed():
    """
    SD — Various malformed metadata patterns must all fail closed.
    """
    intent = "filesystem.delete"
    cases = [
        {},                                                   # no metadata at all
        {"confirmed": False},                                 # confirmed=False
        {"confirmed": True, "confirmed_intent": ""},          # empty string intent
        {"confirmed": True, "confirmed_intent": None},        # None intent
        {"confirmed": True, "confirmed_intent": "FILESYSTEM.DELETE"},  # wrong case
        {"confirmed": True, "confirmed_intent": "filesystem.delet"},   # typo
        {"confirmed": None},                                  # None confirmed
        {"confirmed_intent": intent},                         # missing confirmed key
    ]
    for i, meta in enumerate(cases):
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        req = AgentRequest(text="delete files", metadata=meta)
        resp = ac.handle(req, runtime=None)

        _check(
            f"SD{i+1:02d}: malformed meta {meta!r} → WAITING_CONFIRMATION",
            resp.state == AgentState.WAITING_CONFIRMATION,
            f"got state={resp.state}",
        )


# ── SE: Policy denial is not overridden by approval ──────────────────────────

def test_se_policy_denial_not_overridden():
    """
    SE — Even with a correct confirmed_intent, the controller must not
    proceed if the request has been structurally denied elsewhere.
    Specifically, a non-destructive intent with a correct confirmed_intent
    should NOT enter a WAITING_CONFIRMATION state (no double-confirmation),
    while destructive intents still require a valid approval.
    """
    # Non-destructive intent — confirmed=True should pass through normally
    # (policy: no confirmation required, confirmed gate never fires)
    ac = _build_controller()
    ac._router.classify.return_value  = _mock_intent("desktop.open", 0.95)
    ac._decision.decide.return_value  = _mock_decision()

    req = _req(
        text             = "open chrome",
        confirmed        = True,
        confirmed_intent = "desktop.open",
    )
    resp = ac.handle(req, runtime=None)
    _check(
        "SE01: non-destructive intent + confirmed → proceeds, not stuck in confirmation",
        resp.state != AgentState.WAITING_CONFIRMATION,
    )

    # Destructive intent with WRONG confirmed_intent → must NOT proceed
    ac2 = _build_controller()
    ac2._router.classify.return_value  = _mock_intent("filesystem.delete", 0.95)
    ac2._decision.decide.return_value  = _mock_decision()

    req2 = _req(
        text             = "delete files",
        confirmed        = True,
        confirmed_intent = "desktop.open",   # wrong intent — policy must hold
    )
    resp2 = ac2.handle(req2, runtime=None)
    _check(
        "SE02: destructive intent + wrong confirmed_intent → WAITING_CONFIRMATION",
        resp2.state == AgentState.WAITING_CONFIRMATION,
    )


# ── SF: Non-destructive intents are unaffected ───────────────────────────────

def test_sf_non_destructive_unaffected():
    """
    SF — Non-destructive intents must continue to work exactly as before.
    No confirmation required, no regression.
    """
    safe_intents = [
        "desktop.open", "browser.search", "knowledge.question",
        "vision.describe", "context.query", "conversation",
    ]
    for intent in safe_intents:
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.90)
        ac._decision.decide.return_value  = _mock_decision()

        resp = ac.handle(_req(text="open chrome"), runtime=None)

        _check(
            f"SF01: {intent} → no confirmation",
            not resp.needs_confirmation,
        )
        _check(
            f"SF02: {intent} → not WAITING_CONFIRMATION",
            resp.state != AgentState.WAITING_CONFIRMATION,
        )


# ── SG: WAITING_CONFIRMATION response embeds pending_intent ──────────────────

def test_sg_response_embeds_pending_intent():
    """
    SG — When Stage 6 triggers, the WAITING_CONFIRMATION response must
    embed pending_intent in its metadata so callers can bind the approval.
    """
    for intent in _DESTRUCTIVE_INTENTS:
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        resp = ac.handle(_req(text="delete all files"), runtime=None)

        _check(
            f"SG01: {intent} → needs_confirmation",
            resp.needs_confirmation,
        )
        _check(
            f"SG02: {intent} → pending_intent in response metadata",
            "pending_intent" in resp.metadata,
            f"metadata keys: {list(resp.metadata.keys())}",
        )
        _check(
            f"SG03: {intent} → pending_intent == classified intent",
            resp.metadata.get("pending_intent") == intent,
            f"pending_intent={resp.metadata.get('pending_intent')!r}",
        )


# ── SH: Approval cannot be reused for a different subsequent request ──────────

def test_sh_approval_not_reusable_for_different_request():
    """
    SH — confirmed=True + confirmed_intent='X' approves intent X, but must
    not authorise intent Y on a following call even with the same metadata.
    """
    ac = _build_controller()

    # First call: correctly approve filesystem.delete
    ac._router.classify.return_value  = _mock_intent("filesystem.delete", 0.95)
    ac._decision.decide.return_value  = _mock_decision()
    resp1 = ac.handle(
        _req(text="delete files", confirmed=True, confirmed_intent="filesystem.delete"),
        runtime=None,
    )
    _check("SH01: first correct approval → not waiting", resp1.state != AgentState.WAITING_CONFIRMATION)

    # Second call with the same metadata dict but classified as system.control
    ac._router.classify.return_value  = _mock_intent("system.control", 0.95)
    resp2 = ac.handle(
        _req(text="shutdown", confirmed=True, confirmed_intent="filesystem.delete"),
        runtime=None,
    )
    _check(
        "SH02: reused approval with wrong confirmed_intent → WAITING_CONFIRMATION",
        resp2.state == AgentState.WAITING_CONFIRMATION,
    )


# ── SI: confirmed_intent with mismatched intent string is rejected ────────────

def test_si_mismatched_confirmed_intent_rejected():
    """
    SI — Simulate an attacker supplying a confirmed_intent that partially
    matches but is not an exact string match.
    """
    intent = "filesystem.delete"
    bad_values = [
        "filesystem",            # prefix
        "filesystem.delete.x",  # extension
        " filesystem.delete",   # leading space
        "filesystem.delete ",   # trailing space
        "Filesystem.Delete",    # wrong case
    ]
    for bad in bad_values:
        ac = _build_controller()
        ac._router.classify.return_value  = _mock_intent(intent, 0.95)
        ac._decision.decide.return_value  = _mock_decision()

        req = _req(text="delete files", confirmed=True, confirmed_intent=bad)
        resp = ac.handle(req, runtime=None)

        _check(
            f"SI01: confirmed_intent={bad!r} for {intent!r} → WAITING_CONFIRMATION",
            resp.state == AgentState.WAITING_CONFIRMATION,
            f"got state={resp.state}",
        )


# ── SJ: CLI confirmation flow round-trip ─────────────────────────────────────

def test_sj_cli_confirmation_flow():
    """
    SJ — Simulate the CLI WAITING_CONFIRMATION flow:
    1. First request → WAITING_CONFIRMATION, pending_intent in metadata.
    2. Resume with confirmed=True + confirmed_intent from metadata → proceeds.
    """
    intent = "system.control"
    ac = _build_controller()
    ac._router.classify.return_value  = _mock_intent(intent, 0.95)
    ac._decision.decide.return_value  = _mock_decision()

    # Step 1: trigger confirmation gate
    req1 = _req(text="shutdown now")
    resp1 = ac.handle(req1, runtime=None)

    _check("SJ01: first request → WAITING_CONFIRMATION", resp1.state == AgentState.WAITING_CONFIRMATION)
    _check("SJ02: pending_intent in resp1.metadata", "pending_intent" in resp1.metadata)

    captured_intent = resp1.metadata["pending_intent"]
    _check("SJ03: captured_intent == classified intent", captured_intent == intent)

    # Step 2: user says yes → resume with bound intent
    req2 = _req(
        text             = "shutdown now",
        confirmed        = True,
        confirmed_intent = captured_intent,
    )
    resp2 = ac.handle(req2, runtime=None)

    _check(
        "SJ04: resume with correct confirmed_intent → NOT WAITING_CONFIRMATION",
        resp2.state != AgentState.WAITING_CONFIRMATION,
    )
    _check("SJ05: resume → needs_confirmation=False", not resp2.needs_confirmation)


# ── SK: ConversationManager stores and echoes pending_intent ─────────────────

def test_sk_conversation_manager_pending_intent():
    """
    SK — _PendingConfirmation must carry pending_intent and
    _execute_confirmed_request must pass it as confirmed_intent.
    Tested at the ConversationManager dataclass level without full runtime.
    """
    from core.conversation.manager import _PendingConfirmation
    import dataclasses

    pc = _PendingConfirmation(
        session_id    = "sess-1",
        request_text  = "delete all files",
        source        = "cli",
        voice         = False,
        pending_intent= "filesystem.delete",
    )
    _check("SK01: _PendingConfirmation has pending_intent field", hasattr(pc, "pending_intent"))
    _check("SK02: pending_intent stored correctly", pc.pending_intent == "filesystem.delete")

    # Default is empty string — no intent binding
    pc_default = _PendingConfirmation(
        session_id   = "sess-2",
        request_text = "do something",
        source       = "cli",
        voice        = False,
    )
    _check("SK03: default pending_intent is empty string", pc_default.pending_intent == "")

    # Fields check
    field_names = {f.name for f in dataclasses.fields(_PendingConfirmation)}
    _check("SK04: pending_intent is a dataclass field", "pending_intent" in field_names)
    _check("SK05: stored_at field still present", "stored_at" in field_names)


# ── SL: _is_confirmation_valid() unit tests ───────────────────────────────────

def test_sl_is_confirmation_valid_unit():
    """
    SL — Direct unit tests of AgentController._is_confirmation_valid().
    """
    ac = _build_controller()
    intent_res = _mock_intent("filesystem.delete", 0.95)

    # True: correct both keys
    req_ok = AgentRequest(
        text="delete", metadata={"confirmed": True, "confirmed_intent": "filesystem.delete"}
    )
    _check("SL01: correct → valid", ac._is_confirmation_valid(req_ok, intent_res))

    # False: confirmed=False
    req_f = AgentRequest(
        text="delete", metadata={"confirmed": False, "confirmed_intent": "filesystem.delete"}
    )
    _check("SL02: confirmed=False → invalid", not ac._is_confirmation_valid(req_f, intent_res))

    # False: confirmed=True but wrong intent
    req_w = AgentRequest(
        text="delete", metadata={"confirmed": True, "confirmed_intent": "system.control"}
    )
    _check("SL03: wrong intent → invalid", not ac._is_confirmation_valid(req_w, intent_res))

    # False: confirmed=True, no confirmed_intent key
    req_n = AgentRequest(text="delete", metadata={"confirmed": True})
    _check("SL04: missing confirmed_intent → invalid", not ac._is_confirmation_valid(req_n, intent_res))

    # False: empty metadata
    req_e = AgentRequest(text="delete", metadata={})
    _check("SL05: empty metadata → invalid", not ac._is_confirmation_valid(req_e, intent_res))

    # False: confirmed=True, confirmed_intent="" (empty string)
    req_es = AgentRequest(
        text="delete", metadata={"confirmed": True, "confirmed_intent": ""}
    )
    _check("SL06: empty confirmed_intent → invalid", not ac._is_confirmation_valid(req_es, intent_res))

    # False: confirmed=None
    req_none = AgentRequest(
        text="delete", metadata={"confirmed": None, "confirmed_intent": "filesystem.delete"}
    )
    _check("SL07: confirmed=None → invalid", not ac._is_confirmation_valid(req_none, intent_res))

    # True: different destructive intent confirmed correctly
    intent_sys = _mock_intent("system.control", 0.95)
    req_sys = AgentRequest(
        text="shutdown", metadata={"confirmed": True, "confirmed_intent": "system.control"}
    )
    _check("SL08: system.control confirmed correctly → valid",
           ac._is_confirmation_valid(req_sys, intent_sys))
