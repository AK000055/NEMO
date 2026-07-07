"""
tests/test_phase7_fallback.py
================================
Section 13: Validate Fallback Behavior.
  - No skills loaded
  - No matching skill
  - Skill manager None
  - execute() raises
  - SkillResponse malformed
  - Graceful degradation
"""
import pytest
from unittest.mock import MagicMock
from core.agent_controller import AgentController, AgentRequest
from core.skills.base import (
    Skill, SkillPriorityGroup, SkillRequest, SkillResponse,
)
from core.skills.manager import SkillManager


def _ctrl_no_skills():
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
    ctrl._ctx.resolve_references.return_value = "open chrome"
    ctrl._ctx.update_from_result.return_value = None
    ctrl._router.classify.return_value = _mk_intent("browser.open")
    ctrl._decision.decide.return_value = _mk_decision("browser")
    ctrl._pm.select_provider.return_value = (None, "no provider")
    return ctrl


def _mk_intent(intent, conf=0.9):
    r = MagicMock()
    r.intent = intent; r.confidence = conf; r.entities = []; r.method = "keyword"
    return r


def _mk_decision(engine="browser"):
    r = MagicMock()
    r.engine = engine; r.provider = None; r.planner_required = False; r.confidence = 0.9
    return r


class TestFallbackBehavior:

    def test_no_skill_manager_falls_back_to_runtime(self):
        """No SkillManager attached → runtime.run() is called."""
        ctrl    = _ctrl_no_skills()   # no skill manager attached
        runtime = MagicMock()
        runtime.run.return_value = {"status": "success", "message": "ran"}
        ctrl.handle(AgentRequest(text="open chrome"), runtime=runtime)
        runtime.run.assert_called_once()

    def test_empty_registry_falls_back_to_runtime(self):
        """Empty SkillRegistry (no skills loaded) → runtime.run() is called."""
        ctrl = _ctrl_no_skills()
        sm   = SkillManager()   # no skills loaded
        ctrl.attach_skill_manager(sm)
        runtime = MagicMock()
        runtime.run.return_value = {"status": "success", "message": "ran"}
        ctrl.handle(AgentRequest(text="open chrome"), runtime=runtime)
        runtime.run.assert_called_once()

    def test_no_matching_skill_falls_back_to_runtime(self):
        """Skills loaded but none match intent → runtime.run() is called."""
        ctrl = _ctrl_no_skills()
        sm   = SkillManager()
        sm.load_builtin_skills()
        ctrl.attach_skill_manager(sm)
        # Override intent to something no skill handles
        ctrl._router.classify.return_value = _mk_intent("totally.unknown.intent.xyz")
        runtime = MagicMock()
        runtime.run.return_value = {"status": "success", "message": "ran"}
        ctrl.handle(AgentRequest(text="do something unknown"), runtime=runtime)
        runtime.run.assert_called_once()

    def test_no_runtime_returns_response_without_crash(self):
        """No runtime provided → graceful response without crash."""
        ctrl = _ctrl_no_skills()
        resp = ctrl.handle(AgentRequest(text="open chrome"), runtime=None)
        assert resp is not None   # must return a response
        # Must not raise

    def test_skill_manager_none_request_still_processed(self):
        """skill_manager=None means the standard path runs, no crash."""
        ctrl = _ctrl_no_skills()
        assert ctrl._skill_manager is None
        runtime = MagicMock()
        runtime.run.return_value = {"status": "success"}
        resp = ctrl.handle(AgentRequest(text="open chrome"), runtime=runtime)
        assert resp is not None
        runtime.run.assert_called_once()

    def test_empty_request_raises_at_construction(self):
        """AgentRequest.text is validated at construction — whitespace raises ValueError."""
        with pytest.raises(ValueError, match="non-empty"):
            AgentRequest(text="   ")

