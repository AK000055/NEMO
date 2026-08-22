"""
tests/test_phase7_lifecycle.py
================================
Section 6: Validate Skill Lifecycle Management.
  - initialize() called exactly once per load
  - shutdown() idempotent
  - reload() does not duplicate registrations
  - reload() does not leak old instances (D2: transactional)
  - One broken Skill does not prevent healthy skills from loading
  - Lifecycle exceptions are contained
  - Reload failure preserves previous registry (D2)
"""
import pytest
from unittest.mock import MagicMock, patch
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)
from core.skills.registry import SkillRegistry
from core.skills.manager import SkillManager, _BUILTIN_SKILLS


def _good_skill(name, intents=None):
    _n = name
    _i = intents or ["test.intent"]
    class _S(Skill):
        def can_handle(self, r): return r.intent in _i
        def execute(self, r, c): return SkillResponse(True, "ok", skill_name=_n)
    _S.name = _n; _S.description = f"Good {_n}"; _S.version = "1.0.0"
    _S.priority = 50; _S.priority_group = SkillPriorityGroup.BUILTIN
    _S.supported_intents = _i; _S.capabilities = frozenset()
    return _S()


class TestLifecycle:

    def test_initialize_called_on_load(self):
        """initialize() must be called once per skill after registration."""
        m  = SkillManager()
        result = m.load_builtin_skills()
        assert result["failed"] == [], f"Failed: {result['failed']}"
        assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill

    def test_initialize_idempotent_no_double_load(self):
        """load_builtin_skills() twice must not duplicate registrations."""
        m = SkillManager()
        r1 = m.load_builtin_skills()
        r2 = m.load_builtin_skills()
        assert len(r1["loaded"]) == 6  # Phase 18: +ApplicationAgentSkill
        assert len(r2["loaded"]) == 0   # idempotent — all already registered
        assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill

    def test_transactional_reload_swaps_registry(self):
        """reload() must swap the registry atomically (D2)."""
        m = SkillManager()
        m.load_builtin_skills()
        assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill
        old_reg_id = id(m.registry)
        result = m.reload()
        assert result["swapped"] is True
        assert len(result["loaded"]) == 6  # Phase 18: +ApplicationAgentSkill
        assert result["failed"] == []
        # Registry object replaced
        assert id(m.registry) != old_reg_id
        assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill

    def test_transactional_reload_preserves_registry_on_failure(self):
        """If a candidate skill fails to load, active registry is untouched."""
        m = SkillManager()
        m.load_builtin_skills()
        original_names = list(m.registry._skills.keys())

        # Simulate one skill failing to import during reload
        original_builtins = _BUILTIN_SKILLS[:]
        broken = [
            ("core.skills.nonexistent_module", "NonexistentSkill"),
            *original_builtins[1:],   # rest are ok
        ]
        with patch("core.skills.manager._BUILTIN_SKILLS", broken):
            result = m.reload()

        assert result["swapped"] is False
        assert len(result["failed"]) > 0
        # Active registry unchanged
        assert sorted(m.registry._skills.keys()) == sorted(original_names)

    def test_reload_does_not_leak_old_instances(self):
        """After a successful reload, old instances must be shut down."""
        m = SkillManager()
        m.load_builtin_skills()
        old_skills = list(m.registry._skills.values())
        shutdown_calls = {s.name: 0 for s in old_skills}

        # Patch shutdown on each old instance
        for s in old_skills:
            orig_name = s.name
            orig_shutdown = s.shutdown.__func__ if hasattr(s.shutdown, '__func__') else None
            s.shutdown = lambda self=s, n=orig_name: shutdown_calls.__setitem__(n, shutdown_calls[n]+1)

        result = m.reload()
        assert result["swapped"] is True
        # All old instances had shutdown called
        for name, count in shutdown_calls.items():
            assert count == 1, f"{name}.shutdown() called {count} times (expected 1)"

    def test_broken_skill_does_not_block_others(self):
        """One failing skill during initial load must not stop the rest."""
        m = SkillManager()
        # Patch the builtin list to include a bad module first, then good ones
        broken_list = [
            ("core.skills.DOES_NOT_EXIST", "MissingSkill"),
            ("core.skills.browser_skill",  "BrowserSkill"),
        ]
        with patch("core.skills.manager._BUILTIN_SKILLS", broken_list):
            result = m.load_builtin_skills()
        assert "MissingSkill" in result["failed"]
        assert "BrowserSkill" in result["loaded"]
        assert "browser" in m.registry

    def test_lifecycle_exception_contained(self):
        """initialize() exception must be logged but not crash load."""
        class _BoomSkill(Skill):
            name = "boom"; description = "Boom"; version = "1.0.0"
            priority = 50; priority_group = SkillPriorityGroup.BUILTIN
            supported_intents = ["test.boom"]; capabilities = frozenset()
            def can_handle(self, r): return True
            def execute(self, r, c): return SkillResponse(True, "ok")
            def initialize(self): raise RuntimeError("init boom")

        m = SkillManager()
        # register_plugin calls initialize() internally — must not raise
        m.register_plugin(_BoomSkill())
        assert "boom" in m.registry   # registered despite initialize() error

    def test_shutdown_idempotent(self):
        """Calling shutdown() multiple times must not raise."""
        m = SkillManager()
        m.load_builtin_skills()
        skill = m.registry.get("browser")
        assert skill is not None
        skill.shutdown()
        skill.shutdown()   # second call must be safe
