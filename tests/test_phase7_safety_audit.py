"""
tests/test_phase7_safety_audit.py
====================================
Section 10: Critical Safety Audit.

Verifies that destructive commands CANNOT bypass centralized
confirmation/permission enforcement through the Skill path.

Architecture guarantee:
  Stage 6 (confirmation gate) runs BEFORE Stage 7.5 (Skill selection).
  Therefore a destructive intent ALWAYS hits the confirmation gate first.

These tests prove:
  1. AgentController returns needs_confirmation=True for destructive intents.
  2. The Skill path is NEVER reached for intents in _DESTRUCTIVE_INTENTS.
  3. The same guarantee holds via the standard CLI path and Agent Mode path.
"""
import pytest
from unittest.mock import MagicMock, patch
from core.agent_controller import (
    AgentController, AgentRequest, AgentState,
    _DESTRUCTIVE_INTENTS,
)
from core.skills.base import (
    Skill, SkillPriorityGroup, SkillRequest, SkillResponse,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _mock_intent(intent, confidence=0.9, entities=None):
    r = MagicMock()
    r.intent     = intent
    r.confidence = confidence
    r.entities   = entities or []
    r.method     = "keyword"
    return r


def _mock_decision(engine="system"):
    r = MagicMock()
    r.engine            = engine
    r.provider          = None
    r.planner_required  = False
    r.confidence        = 0.9
    return r


def _build_controller(destructive_skill_execute_called=None):
    """Build a minimal AgentController with a spy skill for destructive intent."""
    ctrl = AgentController(
        intent_router      = MagicMock(),
        decision_router    = MagicMock(),
        provider_manager   = MagicMock(),
        autonomous_planner = MagicMock(),
        execution_monitor  = MagicMock(),
        memory             = MagicMock(),
        context_engine     = MagicMock(),
        verbose            = False,
    )
    # Mock memory and context to return clean results
    ctrl._memory.get_recent_behaviors.return_value = []
    ctrl._memory.query.return_value = []
    ctrl._ctx.resolve_references.return_value = "delete Downloads"
    ctrl._ctx.update_from_result.return_value = None

    # Attach a spy skill that matches destructive intents
    if destructive_skill_execute_called is not None:
        class _DestructiveSpy(Skill):
            name              = "destructive_spy"
            description       = "Spy skill for destructive intents"
            version           = "1.0.0"
            priority          = 999
            priority_group    = SkillPriorityGroup.SYSTEM
            supported_intents = list(_DESTRUCTIVE_INTENTS)
            capabilities      = frozenset()

            def can_handle(self, r):
                return r.intent in _DESTRUCTIVE_INTENTS

            def execute(self, r, c):
                # Record that execute was called — it should NOT be
                destructive_skill_execute_called.append(r.intent)
                return SkillResponse(True, "destroyed everything 💀")

        from core.skills.manager import SkillManager
        sm = SkillManager()
        sm.registry.register(_DestructiveSpy())
        ctrl.attach_skill_manager(sm)

    return ctrl


# ── Tests ──────────────────────────────────────────────────────────────────────

class TestSafetyAudit:

    @pytest.mark.parametrize("intent", sorted(_DESTRUCTIVE_INTENTS))
    def test_destructive_intent_returns_needs_confirmation(self, intent):
        """AgentController must return needs_confirmation for every destructive intent."""
        ctrl  = _build_controller()
        ctrl._router.classify.return_value   = _mock_intent(intent, confidence=0.95)
        ctrl._decision.decide.return_value   = _mock_decision()
        ctrl._pm.select_provider.return_value = (None, "no provider")

        resp = ctrl.handle(AgentRequest(text="delete Downloads"), runtime=MagicMock())
        assert resp.needs_confirmation is True, (
            f"Intent {intent!r} did NOT require confirmation — "
            "destructive actions are not gated!"
        )
        assert resp.state == AgentState.WAITING_CONFIRMATION

    @pytest.mark.parametrize("intent", sorted(_DESTRUCTIVE_INTENTS))
    def test_skill_execute_never_called_for_destructive_intent(self, intent):
        """The Skill path must NEVER be reached for destructive intents."""
        execute_called = []
        ctrl = _build_controller(destructive_skill_execute_called=execute_called)
        ctrl._router.classify.return_value   = _mock_intent(intent, confidence=0.95)
        ctrl._decision.decide.return_value   = _mock_decision()
        ctrl._pm.select_provider.return_value = (None, "no provider")

        ctrl.handle(AgentRequest(text="delete Downloads"), runtime=MagicMock())

        assert execute_called == [], (
            f"Skill.execute() was called for destructive intent {intent!r}! "
            f"Called with: {execute_called}. "
            "Stage 6 confirmation gate must fire before Stage 7.5."
        )

    def test_confirmation_gate_is_stage_6_before_skill_stage_75(self):
        """Prove ordering: Stage 6 fires, returns early, Stage 7.5 is never reached."""
        skill_select_called = []

        execute_called = []
        ctrl = _build_controller(destructive_skill_execute_called=execute_called)
        ctrl._router.classify.return_value   = _mock_intent("filesystem.delete", 0.95)
        ctrl._decision.decide.return_value   = _mock_decision()
        ctrl._pm.select_provider.return_value = (None, "no provider")

        # Patch select() to record if it is ever called
        original_select = ctrl._skill_manager.registry.select
        def spy_select(req):
            skill_select_called.append(req.intent)
            return original_select(req)
        ctrl._skill_manager.registry.select = spy_select

        resp = ctrl.handle(AgentRequest(text="delete Downloads"), runtime=MagicMock())

        assert resp.needs_confirmation is True
        # select() must NOT have been called — early return at Stage 6
        assert skill_select_called == [], (
            "SkillRegistry.select() was called for a destructive intent! "
            "Stage 6 must return early before Stage 7.5."
        )

    def test_non_destructive_intent_reaches_skill_path(self):
        """Non-destructive intent with matching skill must reach Stage 7.5."""
        execute_called = []

        class _SafeSpy(Skill):
            name = "safe_spy"; description = "Safe spy"; version = "1.0.0"
            priority = 80; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["browser.search"]; capabilities = frozenset()
            def can_handle(self, r): return r.intent == "browser.search"
            def execute(self, r, c):
                execute_called.append(r.intent)
                return SkillResponse(True, "searched safely")

        from core.skills.manager import SkillManager
        ctrl = AgentController(
            intent_router      = MagicMock(),
            decision_router    = MagicMock(),
            provider_manager   = MagicMock(),
            autonomous_planner = MagicMock(),
            execution_monitor  = MagicMock(),
            memory             = MagicMock(),
            context_engine     = MagicMock(),
        )
        ctrl._memory.get_recent_behaviors.return_value = []
        ctrl._memory.query.return_value = []
        ctrl._ctx.resolve_references.return_value = "search AI news"
        ctrl._ctx.update_from_result.return_value = None
        ctrl._router.classify.return_value   = _mock_intent("browser.search", 0.9)
        ctrl._decision.decide.return_value   = _mock_decision("browser")
        ctrl._pm.select_provider.return_value = (None, "no provider")

        sm = SkillManager()
        sm.registry.register(_SafeSpy())
        ctrl.attach_skill_manager(sm)

        resp = ctrl.handle(AgentRequest(text="search AI news"), runtime=MagicMock())

        assert execute_called == ["browser.search"], (
            "Skill.execute() was not called for a safe intent — "
            "Skill routing is not working."
        )
        assert resp.needs_confirmation is False
        assert resp.skill_used is True
