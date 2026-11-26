"""
tests/test_dev1_4_classification.py
=====================================
DEV-1.4 Priority 1: Fail-closed development request classification tests.

Tests the distinction between:
  Category A — ordinary requests (no dev auth required, no token present)
  Category B — development-authorized requests (token present OR skill requires auth)

For each denial scenario, verifies the spy skill's execute() was NOT called.
"""
from __future__ import annotations

import pathlib
import tempfile
import time
import threading
import uuid
from unittest.mock import MagicMock, patch, call
import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse
from core.skills.base import Skill, DevelopmentSkill, SkillRequest, SkillContext, SkillResponse
from core.skills.registry import SkillRegistry
from core.development.project_scope import ProjectScope
from core.development.work_scope_registry import WorkScopeRegistry
from core.development.task_store import DevelopmentTaskStore
from core.development.audit_record import get_shared_audit_log


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_project_scope(root: pathlib.Path) -> ProjectScope:
    return ProjectScope(name="test-project", root=root)


def _make_registry(tmpdir: pathlib.Path, require_audit: bool = True):
    audit_path = tmpdir / "dev_audit.jsonl"
    audit = get_shared_audit_log(audit_path, enable_hash_chain=True)
    reg = WorkScopeRegistry(audit_log=audit, require_audit=require_audit)
    return reg, audit


def _make_store(tmpdir: pathlib.Path) -> DevelopmentTaskStore:
    reg, _ = _make_registry(tmpdir)
    ps = _make_project_scope(tmpdir)
    return DevelopmentTaskStore(registry=reg, project_scope=ps, agent_id="test-agent")


def _make_controller() -> AgentController:
    """Minimal AgentController with all required attrs initialized."""
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None
    ctrl._dev_store = None
    ctrl._project_scope = None
    ctrl._skills = {}
    ctrl._lock = __import__("threading").Lock()
    return ctrl


class _SpySkill(Skill):
    """Ordinary skill that records execute() calls."""
    name = "spy_ordinary"
    description = "Spy ordinary skill for testing"
    supported_intents = ["test.ordinary"]
    requires_dev_authorization = False
    _execute_calls: int = 0

    def can_handle(self, request: SkillRequest) -> bool:
        return request.intent == "test.ordinary"

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        _SpySkill._execute_calls += 1
        return SkillResponse(success=True, message="ordinary ok", skill_name=self.name)


class _SpyDevSkill(DevelopmentSkill):
    """Development skill that records execute() calls."""
    name = "spy_dev"
    description = "Spy development skill for testing"
    supported_intents = ["test.dev"]
    _execute_calls: int = 0

    def can_handle(self, request: SkillRequest) -> bool:
        return request.intent == "test.dev"

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        _SpyDevSkill._execute_calls += 1
        return SkillResponse(success=True, message="dev ok", skill_name=self.name)


# ── Fixtures ────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_spy_counts():
    """Reset spy execute counters before each test."""
    _SpySkill._execute_calls = 0
    _SpyDevSkill._execute_calls = 0
    yield


def _make_full_controller(store=None, with_skill_manager=True):
    """
    Build a fully initialized AgentController suitable for handle() calls.
    Patches heavy subsystems to avoid real network/disk.
    Sets every attribute accessed by handle() so tests don't fail on
    AttributeError for unrelated code paths.
    """
    from unittest.mock import MagicMock
    from core.agent_controller import AgentController, AgentState, AgentMetrics
    from collections import deque
    import threading
    from core.skills.manager import SkillManager

    ctrl = AgentController.__new__(AgentController)

    # ── Core state ────────────────────────────────────────────────────────────
    ctrl._state   = AgentState.IDLE
    ctrl._metrics = AgentMetrics()
    ctrl._history = deque(maxlen=20)
    ctrl._verbose = False
    ctrl._clr_thr = 0.5
    ctrl._confirm_intents = set()
    ctrl._agent_id = "test-agent"

    # ── Subsystems that may be None (handle() checks before use) ─────────────
    ctrl._memory              = None
    ctrl._monitor             = None
    ctrl._loop                = None
    ctrl._knowledge_engine    = None
    ctrl._cse                 = None
    ctrl._planner             = None
    ctrl._capability_planner  = None
    ctrl._orchestration_engine = None
    ctrl._plan_store          = None
    ctrl._approval_state_store = None
    ctrl._durable_confirmation_store = None
    ctrl._reflection_engine   = None
    ctrl._api_service         = None
    ctrl._ctx                 = None
    ctrl._step_presenter      = None

    # ── Routing (mocked) ──────────────────────────────────────────────────────
    ctrl._pm = MagicMock()
    ctrl._pm.select_provider.return_value = ("mock", "mock")
    ctrl._router   = MagicMock()
    ctrl._decision = MagicMock()

    # ── Dev authorization ─────────────────────────────────────────────────────
    ctrl._dev_registry  = None
    ctrl._dev_store     = None
    ctrl._project_scope = None

    # ── Dispatch intent state ─────────────────────────────────────────────────
    ctrl._dispatch_intent_blocked       = False
    ctrl._dispatch_intent_block_reason  = None
    ctrl._dispatch_recovery_ready       = False
    ctrl._dispatch_recovery_failure_reason = None
    ctrl._approval_recovery_ready       = False
    ctrl._approval_recovery_failure_reason = None
    ctrl._stranded_plan_ids             = set()
    ctrl._consumed_bindings             = set()

    # ── Plan locks (Phase 25C-4) ──────────────────────────────────────────────
    ctrl._active_plan_locks       = {}
    ctrl._active_plan_locks_mutex = threading.Lock()

    # ── Bound methods — real implementations live on the class so __new__ objects
    #    still have them; only override if the class method would cause side effects.
    #    _set_state, _finalize, _error_response, _needs_clarification,
    #    _needs_confirmation, _is_confirmation_valid, _should_plan,
    #    _consult_memory, _consult_context, _build_*, _composite_confidence,
    #    _get_plan_lock, _record_metrics, etc. are all class methods and are
    #    inherited automatically; no override needed here.

    # ── Skill manager ─────────────────────────────────────────────────────────
    if with_skill_manager:
        sm = SkillManager()
        ctrl._skill_manager = sm
    else:
        ctrl._skill_manager = None

    # ── Wire dev store if provided ────────────────────────────────────────────
    if store is not None:
        ctrl.attach_dev_store(store)

    # ── Mock runtime (required for handle() to enter the skill manager block) ─
    # handle() guards: if self._skill_manager is not None and runtime is not None
    ctrl._mock_runtime = MagicMock()

    return ctrl


def _register_skill(ctrl: AgentController, skill: Skill):
    ctrl._skill_manager.registry.register(skill)


def _make_request(intent: str, text: str = "test", dev_token: str = None,
                  metadata: dict = None) -> AgentRequest:
    meta = dict(metadata or {})
    if dev_token is not None:
        meta["dev_task_token"] = dev_token
    return AgentRequest(text=text, source="test", metadata=meta)


def _patch_routing(ctrl, intent: str, confidence: float = 0.9):
    """Make IntentRouter and DecisionRouter return a known intent."""
    from unittest.mock import MagicMock
    intent_result = MagicMock()
    intent_result.intent = intent
    intent_result.confidence = confidence
    intent_result.entities = []
    intent_result.method = "mock"
    ctrl._router.classify.return_value = intent_result

    decision_result = MagicMock()
    decision_result.engine = "skill"
    decision_result.provider = None
    decision_result.planner_required = False
    ctrl._decision.decide.return_value = decision_result
    return intent_result


# ══════════════════════════════════════════════════════════════════════════════
# FC-1: Ordinary request, ordinary skill, no development token → normal exec
# ══════════════════════════════════════════════════════════════════════════════

def test_fc1_ordinary_request_ordinary_skill(tmp_path):
    """
    FC-1: Ordinary request with no token and ordinary skill executes normally.
    live_auth_handle must be None in context.
    """
    ctrl = _make_full_controller()
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    req = _make_request("test.ordinary")
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert _SpySkill._execute_calls == 1, "Ordinary skill must execute"
    assert resp is not None


def test_fc1_ordinary_skill_no_store(tmp_path):
    """FC-1: No dev store attached — ordinary request still runs."""
    ctrl = _make_full_controller(store=None)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    req = _make_request("test.ordinary")
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)
    assert _SpySkill._execute_calls == 1


# ══════════════════════════════════════════════════════════════════════════════
# FC-2: Invalid / empty / expired / revoked development tokens must be denied
# ══════════════════════════════════════════════════════════════════════════════

def test_fc2_invalid_token_denied(tmp_path):
    """
    FC-2: An invalid (not registered) token must be denied.
    The ordinary spy skill must NOT execute.
    """
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    # Provide a syntactically valid UUID4 that is not registered
    fake_token = str(uuid.uuid4())
    req = _make_request("test.ordinary", dev_token=fake_token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "Invalid token must deny"
    assert _SpySkill._execute_calls == 0, "Skill must NOT execute with invalid token"


def test_fc2_empty_string_token_denied(tmp_path):
    """
    FC-2: Explicitly supplied empty dev_task_token must be DENIED.
    Key present with empty string value → malformed credential → deny immediately.
    Skill must NOT execute.
    """
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    # Key explicitly present with empty string
    req = _make_request("test.ordinary", metadata={"dev_task_token": ""})
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, (
        "Explicitly empty dev_task_token must be denied (malformed credential)"
    )
    assert _SpySkill._execute_calls == 0, (
        "Skill must NOT execute when dev_task_token key is present but empty"
    )


def test_fc2_whitespace_token_denied(tmp_path):
    """
    FC-2: Whitespace-only dev_task_token must be DENIED.
    Key present with '   ' value → malformed credential → deny immediately.
    Skill must NOT execute.
    """
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    for ws_token in ["   ", "\t", "\n", "  \t  "]:
        _SpySkill._execute_calls = 0
        req = _make_request("test.ordinary", metadata={"dev_task_token": ws_token})
        resp = ctrl.handle(req, runtime=ctrl._mock_runtime)
        assert resp.success is False, (
            f"Whitespace token {ws_token!r} must be denied"
        )
        assert _SpySkill._execute_calls == 0, (
            f"Skill must NOT execute with whitespace-only token {ws_token!r}"
        )


def test_fc2_non_string_token_denied(tmp_path):
    """
    FC-2: Non-string dev_task_token values must be DENIED.
    Integer, float, None, list, dict → all malformed → deny immediately.
    Skill must NOT execute.
    """
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    for bad_value in [0, 42, 3.14, None, [], {}, True, False, b"bytes"]:
        _SpySkill._execute_calls = 0
        req = _make_request("test.ordinary", metadata={"dev_task_token": bad_value})
        resp = ctrl.handle(req, runtime=ctrl._mock_runtime)
        assert resp.success is False, (
            f"Non-string token {bad_value!r} (type={type(bad_value).__name__}) must be denied"
        )
        assert _SpySkill._execute_calls == 0, (
            f"Skill must NOT execute with non-string token {bad_value!r}"
        )


def test_fc2_absent_token_key_is_ordinary(tmp_path):
    """
    FC-2 / FC-1 compatibility: Absent dev_task_token key → ordinary execution.
    Key must be ABSENT (not present with empty value) to be treated as ordinary.
    """
    ctrl = _make_full_controller(store=None)  # No store needed for ordinary
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    # No dev_task_token key at all
    req = AgentRequest(text="ordinary request", source="test", metadata={})
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert _SpySkill._execute_calls == 1, (
        "Absent dev_task_token key must result in ordinary execution"
    )


def test_fc2_expired_token_denied(tmp_path):
    """FC-2: Expired token (ttl=0.001s) must be denied."""
    store = _make_store(tmp_path)
    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="expire-test", project_scope=ps, ttl_seconds=0.001)
    time.sleep(0.05)  # Let TTL expire

    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    req = _make_request("test.ordinary", dev_token=token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "Expired token must deny"
    assert _SpySkill._execute_calls == 0, "Skill must NOT execute with expired token"


def test_fc2_revoked_token_denied(tmp_path):
    """FC-2: Revoked token must be denied."""
    store = _make_store(tmp_path)
    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="revoke-test", project_scope=ps)
    store.revoke_task(token)  # Revoke before request

    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    req = _make_request("test.ordinary", dev_token=token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "Revoked token must deny"
    assert _SpySkill._execute_calls == 0, "Skill must NOT execute with revoked token"


def test_fc2_valid_token_authorizes(tmp_path):
    """FC-2: Valid token + store → authorization succeeds, ordinary skill executes."""
    store = _make_store(tmp_path)
    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="valid-test", project_scope=ps)

    ctrl = _make_full_controller(store=store)
    skill = _SpySkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.ordinary")

    req = _make_request("test.ordinary", dev_token=token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert _SpySkill._execute_calls == 1, "Valid token → skill must execute"


# ══════════════════════════════════════════════════════════════════════════════
# FC-3: DevelopmentSkill cannot execute without authorization
# ══════════════════════════════════════════════════════════════════════════════

def test_fc3_dev_skill_no_token_denied(tmp_path):
    """
    FC-3: A DevelopmentSkill with no token supplied → denied.
    Skill.execute() must NOT be called.
    """
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpyDevSkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.dev")

    req = _make_request("test.dev")  # No dev_task_token
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "DevelopmentSkill without token must deny"
    assert _SpyDevSkill._execute_calls == 0, "DevelopmentSkill.execute() must NOT be called"


def test_fc3_dev_skill_no_store_denied(tmp_path):
    """FC-3: DevelopmentSkill with no store attached → denied."""
    ctrl = _make_full_controller(store=None)
    skill = _SpyDevSkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.dev")

    req = _make_request("test.dev")  # No token, no store
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "DevelopmentSkill without store must deny"
    assert _SpyDevSkill._execute_calls == 0


def test_fc3_dev_skill_invalid_token_denied(tmp_path):
    """FC-3: DevelopmentSkill with invalid token → denied."""
    store = _make_store(tmp_path)
    ctrl = _make_full_controller(store=store)
    skill = _SpyDevSkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.dev")

    req = _make_request("test.dev", dev_token=str(uuid.uuid4()))
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "DevelopmentSkill with invalid token must deny"
    assert _SpyDevSkill._execute_calls == 0


def test_fc3_dev_skill_valid_token_executes(tmp_path):
    """FC-3: DevelopmentSkill with valid token → executes with live handle."""
    store = _make_store(tmp_path)
    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="dev-exec-test", project_scope=ps)

    ctrl = _make_full_controller(store=store)

    # We need to intercept what context is passed to verify live_auth_handle is set
    received_contexts = []
    class _InstrumentedDevSkill(DevelopmentSkill):
        name = "instrumented_dev"
        description = "Instrumented dev skill"
        supported_intents = ["test.dev.instrumented"]
        def can_handle(self, req): return req.intent == "test.dev.instrumented"
        def execute(self, req, ctx):
            received_contexts.append(ctx)
            return SkillResponse(success=True, message="ok", skill_name=self.name)

    skill = _InstrumentedDevSkill()
    ctrl._skill_manager.registry.register(skill)
    _patch_routing(ctrl, "test.dev.instrumented")

    req = _make_request("test.dev.instrumented", dev_token=token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert len(received_contexts) == 1, "Skill must have executed"
    ctx = received_contexts[0]
    assert ctx.live_auth_handle is not None, (
        "live_auth_handle must be non-None for valid development request"
    )
    assert ctx.work_scope is not None, "work_scope must be set"


# ══════════════════════════════════════════════════════════════════════════════
# FC-8/FC-9: Revocation prevents subsequent I/O; failed auth blocks execution
# ══════════════════════════════════════════════════════════════════════════════

def test_fc8_revocation_after_context_issuance(tmp_path):
    """
    FC-8: Token revoked AFTER request arrives but BEFORE protected I/O.
    The LiveAuthHandle's authorize() must observe the revocation.
    """
    store = _make_store(tmp_path)
    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="revoke-io-test", project_scope=ps)

    from core.development.scope_enforcer import ScopeEnforcer
    from core.development.io_broker import DevIOBroker, DevIOBrokerError

    ctx = store.issue_context(token=token, agent_id="test-agent")
    enforcer = ScopeEnforcer(ps)
    handle = store.create_live_handle(context=ctx, enforcer=enforcer)
    broker = DevIOBroker(live_handle=handle, agent_id="test-agent")

    test_file = tmp_path / "revoke_test.txt"
    broker.write_text(test_file, "before revocation")
    assert test_file.read_text() == "before revocation"

    # Revoke the task
    store.revoke_task(token)

    # Subsequent I/O must fail
    with pytest.raises(DevIOBrokerError):
        broker.read_text(test_file)

    # File content must be unchanged (no write after revocation)
    assert test_file.read_text() == "before revocation"


def test_fc9_auth_context_failure_blocks_execution(tmp_path):
    """
    FC-9: If context issuance fails (e.g. store raises), execution is blocked.
    """
    store = _make_store(tmp_path)
    # Patch issue_context to raise
    original = store.issue_context
    def raising_issue_context(*a, **kw):
        raise RuntimeError("simulated context issuance failure")
    store.issue_context = raising_issue_context

    ps = _make_project_scope(tmp_path)
    token = store.create_task(task_id="ctx-fail-test", project_scope=ps)

    ctrl = _make_full_controller(store=store)
    skill = _SpyDevSkill()
    _register_skill(ctrl, skill)
    _patch_routing(ctrl, "test.dev")

    req = _make_request("test.dev", dev_token=token)
    resp = ctrl.handle(req, runtime=ctrl._mock_runtime)

    assert resp.success is False, "Context issuance failure must deny"
    assert _SpyDevSkill._execute_calls == 0, "Skill must NOT execute when context issuance fails"
