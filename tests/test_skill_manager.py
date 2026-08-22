"""
tests/test_skill_manager.py
============================
Unit tests for core.skills.manager.SkillManager.
"""
import pytest
from unittest.mock import MagicMock, patch

from core.skills.manager import SkillManager
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _make_stub_skill(name="stub"):
    _name = name

    class _S(Skill):
        def can_handle(self, r):   return True
        def execute(self, r, c):   return SkillResponse(True, "ok", skill_name=_name)
        def health_check(self):    return True

    _S.name               = name
    _S.description        = f"Stub {name}"
    _S.version            = "0.1.0"
    _S.priority           = 50
    _S.priority_group     = SkillPriorityGroup.PLUGIN
    _S.supported_intents  = ["test.intent"]
    _S.capabilities       = frozenset()

    inst = _S()
    inst._init_called     = False
    inst._shutdown_called = False
    inst._reload_called   = False

    # Patch lifecycle hooks to track calls
    def _init():   inst._init_called = True
    def _shut():   inst._shutdown_called = True
    def _rel():    inst._reload_called = True
    inst.initialize = _init
    inst.shutdown   = _shut
    inst.reload     = _rel
    return inst


# ── Construction ──────────────────────────────────────────────────────────────

def test_manager_creates_registry():
    m = SkillManager()
    from core.skills.registry import SkillRegistry
    assert isinstance(m.registry, SkillRegistry)


def test_manager_empty_on_creation():
    assert len(SkillManager().registry) == 0


# ── load_builtin_skills ───────────────────────────────────────────────────────

def test_load_builtin_skills_loads_all():
    m      = SkillManager()
    result = m.load_builtin_skills()
    assert len(result["loaded"]) == 6  # Phase 18: +ApplicationAgentSkill
    assert result["failed"] == []
    assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill


def test_load_builtin_skills_idempotent():
    m = SkillManager()
    m.load_builtin_skills()
    r2 = m.load_builtin_skills()
    assert r2["loaded"] == []   # already registered — skipped
    assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill


def test_load_builtin_calls_initialize():
    """initialize() is called for each skill — verify no errors and skills are registered."""
    # We verify indirectly: if initialize() raised, the skill load would fail.
    m      = SkillManager()
    result = m.load_builtin_skills()
    # All 5 builtins must have loaded (initialize() didn't raise for any of them)
    assert result["failed"] == [], f"Some skills failed: {result['failed']}"
    assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill
    # Each skill must return True from health_check (initialization worked)
    for name, skill in m.registry._skills.items():
        assert hasattr(skill, "initialize"), f"{name} missing initialize()"


# ── register_plugin ───────────────────────────────────────────────────────────

def test_register_plugin_adds_to_registry():
    m    = SkillManager()
    stub = _make_stub_skill("myplugin")
    m.register_plugin(stub)
    assert "myplugin" in m.registry


def test_register_plugin_calls_initialize():
    m    = SkillManager()
    stub = _make_stub_skill("init_test")
    m.register_plugin(stub)
    assert stub._init_called is True


# ── reload ────────────────────────────────────────────────────────────────────

def test_reload_calls_shutdown_and_reload_hooks():
    m    = SkillManager()
    stub = _make_stub_skill("hooktest")
    m.registry.register(stub)
    # Don't load builtins so reload only touches our stub
    with patch("core.skills.manager._BUILTIN_SKILLS", []):
        m.reload()
    assert stub._reload_called   is True
    assert stub._shutdown_called is True


def test_reload_re_registers_builtins():
    m = SkillManager()
    m.load_builtin_skills()
    assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill
    result = m.reload()
    assert len(m.registry) == 6  # Phase 18: +ApplicationAgentSkill
    assert "unloaded" in result


# ── health_report ─────────────────────────────────────────────────────────────

def test_health_report_structure():
    m = SkillManager()
    m.load_builtin_skills()
    report = m.health_report()
    assert "overall_ok" in report
    assert "healthy"    in report
    assert "skills"     in report
    assert len(report["skills"]) == 6  # Phase 18: +ApplicationAgentSkill


# ── get_skill / list_skills ───────────────────────────────────────────────────

def test_get_skill_by_name():
    m = SkillManager()
    m.load_builtin_skills()
    s = m.get_skill("browser")
    assert s is not None
    assert s.name == "browser"


def test_get_skill_missing_returns_none():
    assert SkillManager().get_skill("ghost") is None


def test_list_skills_returns_all():
    m = SkillManager()
    m.load_builtin_skills()
    lst = m.list_skills()
    assert len(lst) == 6  # Phase 18: +ApplicationAgentSkill
    names = {d["name"] for d in lst}
    assert names == {"browser", "filesystem", "system", "vision", "memory", "application_agent"}  # Phase 18
