"""
tests/test_phase7_atmost_once.py
===================================
Section 11: Validate at-most-once side-effect execution (D1 fix).

When Skill.execute() raises an exception after being called,
AgentController must NOT fall back to runtime.run().
"""
import pytest
from unittest.mock import MagicMock, call
from core.agent_controller import AgentController, AgentRequest
from core.skills.base import (
    Skill, SkillPriorityGroup, SkillRequest, SkillResponse,
)
from core.skills.manager import SkillManager


def _build_controller_with_skill(skill_instance):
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
    ctrl._ctx.resolve_references.return_value = "test request"
    ctrl._ctx.update_from_result.return_value = None

    mock_intent = MagicMock()
    mock_intent.intent     = "browser.search"
    mock_intent.confidence = 0.9
    mock_intent.entities   = []
    mock_intent.method     = "keyword"
    ctrl._router.classify.return_value = mock_intent

    mock_decision = MagicMock()
    mock_decision.engine           = "browser"
    mock_decision.provider         = None
    mock_decision.planner_required = False
    mock_decision.confidence       = 0.9
    ctrl._decision.decide.return_value = mock_decision
    ctrl._pm.select_provider.return_value = (None, "no provider")

    sm = SkillManager()
    sm.registry.register(skill_instance)
    ctrl.attach_skill_manager(sm)
    return ctrl


class TestAtMostOnce:

    def test_skill_execute_raises_does_not_call_runtime_run(self):
        """If execute() raises, runtime.run() must NOT be called (D1)."""
        class _BoomSkill(Skill):
            name = "boom"; description = "boom"; version = "1.0.0"
            priority = 999; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["browser.search"]; capabilities = frozenset()
            def can_handle(self, r): return True
            def execute(self, r, c):
                raise RuntimeError("side effect already started!")

        ctrl    = _build_controller_with_skill(_BoomSkill())
        runtime = MagicMock()

        ctrl.handle(AgentRequest(text="test"), runtime=runtime)

        # runtime.run() must NOT have been called after execute() raised
        runtime.run.assert_not_called(), (
            "runtime.run() was called after execute() raised — "
            "D1 double-execution prevention failed!"
        )

    def test_skill_selection_error_allows_fallback(self):
        """If SELECTION fails (before execute), runtime.run() IS allowed."""
        class _SelectorCrashSkill(Skill):
            name = "crasher"; description = "crash"; version = "1.0.0"
            priority = 999; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["browser.search"]; capabilities = frozenset()
            def can_handle(self, r): raise RuntimeError("selection crash")
            def execute(self, r, c): return SkillResponse(True, "ok")

        ctrl    = _build_controller_with_skill(_SelectorCrashSkill())
        runtime = MagicMock()
        runtime.run.return_value = {"status": "success", "message": "ran"}

        ctrl.handle(AgentRequest(text="test"), runtime=runtime)

        # runtime.run() SHOULD be called because selection failed (no side effect)
        runtime.run.assert_called_once()

    def test_execute_failure_records_metric(self):
        """A failing execute() must record failure metric in registry."""
        execute_count = [0]

        class _FailSkill(Skill):
            name = "fail"; description = "fail"; version = "1.0.0"
            priority = 999; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["browser.search"]; capabilities = frozenset()
            def can_handle(self, r): return True
            def execute(self, r, c):
                execute_count[0] += 1
                raise RuntimeError("fail after start")

        ctrl    = _build_controller_with_skill(_FailSkill())
        runtime = MagicMock()
        ctrl.handle(AgentRequest(text="test"), runtime=runtime)

        stats = ctrl._skill_manager.registry.get_stats("fail")
        assert stats["uses"] == 1
        assert stats["failures"] == 1
        assert execute_count[0] == 1   # execute called exactly once

    def test_successful_skill_execution_does_not_call_runtime_run(self):
        """A successfully executed skill must prevent runtime.run() call."""
        class _OkSkill(Skill):
            name = "ok"; description = "ok"; version = "1.0.0"
            priority = 999; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["browser.search"]; capabilities = frozenset()
            def can_handle(self, r): return True
            def execute(self, r, c): return SkillResponse(True, "done!")

        ctrl    = _build_controller_with_skill(_OkSkill())
        runtime = MagicMock()
        ctrl.handle(AgentRequest(text="test"), runtime=runtime)
        runtime.run.assert_not_called()
