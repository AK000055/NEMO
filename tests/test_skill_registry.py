"""
tests/test_skill_registry.py
============================
Unit tests for core.skills.registry.SkillRegistry.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)
from core.skills.registry import SkillRegistry


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_skill(
    name="test_skill",
    intents=None,
    caps=None,
    priority=50,
    group=SkillPriorityGroup.BUILTIN,
    health=True,
):
    """Return a concrete Skill stub with proper abstract method implementations."""
    _intents = intents or ["test.intent"]
    _health  = health
    _name    = name

    class _S(Skill):
        def can_handle(self, req):
            return req.intent in _intents
        def execute(self, req, ctx):
            return SkillResponse(True, "ok", skill_name=_name)
        def health_check(self):
            return _health

    _S.name               = name
    _S.description        = f"Test skill {name}"
    _S.version            = "1.0.0"
    _S.priority           = priority
    _S.priority_group     = group
    _S.supported_intents  = _intents
    _S.capabilities       = frozenset(caps or [])
    return _S()


def _req(intent="test.intent", conf=0.9):
    return SkillRequest(text="test", intent=intent, confidence=conf)


# ── Registration ──────────────────────────────────────────────────────────────

def test_register_and_contains():
    reg  = SkillRegistry()
    skill = _make_skill("alpha")
    reg.register(skill)
    assert "alpha" in reg
    assert len(reg) == 1


def test_register_duplicate_raises():
    reg = SkillRegistry()
    reg.register(_make_skill("dup"))
    with pytest.raises(ValueError, match="already registered"):
        reg.register(_make_skill("dup"))


def test_register_non_skill_raises():
    reg = SkillRegistry()
    with pytest.raises(TypeError):
        reg.register("not-a-skill")


def test_register_empty_name_raises():
    reg = SkillRegistry()
    s   = _make_skill("alpha")
    s.name = ""
    with pytest.raises(ValueError, match="non-empty"):
        reg.register(s)


def test_unregister_existing():
    reg = SkillRegistry()
    reg.register(_make_skill("beta"))
    assert reg.unregister("beta") is True
    assert "beta" not in reg


def test_unregister_missing_returns_false():
    reg = SkillRegistry()
    assert reg.unregister("ghost") is False


# ── Lookup ────────────────────────────────────────────────────────────────────

def test_get_returns_skill():
    reg = SkillRegistry()
    s   = _make_skill("gamma")
    reg.register(s)
    assert reg.get("gamma") is s


def test_get_missing_returns_none():
    reg = SkillRegistry()
    assert reg.get("missing") is None


def test_find_by_capability():
    reg = SkillRegistry()
    reg.register(_make_skill("fs", caps=[SkillCapability.FILESYSTEM]))
    reg.register(_make_skill("br", caps=[SkillCapability.BROWSER]))
    result = reg.find_by_capability(SkillCapability.FILESYSTEM)
    assert len(result) == 1
    assert result[0].name == "fs"


# ── Selection ─────────────────────────────────────────────────────────────────

def test_select_returns_none_when_empty():
    reg = SkillRegistry()
    assert reg.select(_req()) is None


def test_select_returns_matching_skill():
    reg = SkillRegistry()
    reg.register(_make_skill("alpha", intents=["test.intent"]))
    result = reg.select(_req("test.intent"))
    assert result is not None
    skill, score = result
    assert skill.name == "alpha"
    assert score > 0


def test_select_returns_none_when_no_match():
    reg = SkillRegistry()
    reg.register(_make_skill("alpha", intents=["browser.search"]))
    assert reg.select(_req("filesystem")) is None


def test_select_higher_priority_wins_same_group():
    reg = SkillRegistry()
    reg.register(_make_skill("low",  intents=["test.intent"], priority=30))
    reg.register(_make_skill("high", intents=["test.intent"], priority=80))
    skill, _ = reg.select(_req())
    assert skill.name == "high"


def test_select_priority_group_overrides_priority():
    """A BUILTIN skill beats a PLUGIN skill even if plugin has higher priority."""
    reg = SkillRegistry()
    reg.register(_make_skill(
        "builtin_low", intents=["test.intent"],
        priority=10, group=SkillPriorityGroup.BUILTIN
    ))
    reg.register(_make_skill(
        "plugin_high", intents=["test.intent"],
        priority=999, group=SkillPriorityGroup.PLUGIN
    ))
    skill, _ = reg.select(_req())
    assert skill.name == "builtin_low"


def test_select_core_beats_builtin():
    reg = SkillRegistry()
    reg.register(_make_skill("b", intents=["x"], priority=100, group=SkillPriorityGroup.BUILTIN))
    reg.register(_make_skill("c", intents=["x"], priority=1,   group=SkillPriorityGroup.CORE))
    skill, _ = reg.select(_req("x"))
    assert skill.name == "c"


def test_select_unhealthy_still_selected_but_penalised():
    """Unhealthy skills get a 1.0 vs 1.1 bonus — can still be selected if only option."""
    reg = SkillRegistry()
    reg.register(_make_skill("sick", intents=["test.intent"], health=False))
    result = reg.select(_req())
    assert result is not None
    assert result[0].name == "sick"


def test_select_prefers_healthy_over_unhealthy():
    reg = SkillRegistry()
    reg.register(_make_skill("healthy", intents=["x"], priority=50, health=True))
    reg.register(_make_skill("sick",    intents=["x"], priority=50, health=False))
    skill, _ = reg.select(_req("x"))
    assert skill.name == "healthy"


def test_select_can_handle_exception_skips_skill():
    """A skill whose can_handle() raises should be skipped gracefully."""
    class _BadSkill(Skill):
        name              = "bad"
        description       = "Bad skill"
        version           = "1.0.0"
        priority          = 50
        priority_group    = SkillPriorityGroup.BUILTIN
        supported_intents = ["x"]
        capabilities      = frozenset()

        def can_handle(self, req):
            raise RuntimeError("boom")

        def execute(self, req, ctx):
            return SkillResponse(True, "ok")

    reg = SkillRegistry()
    reg.register(_BadSkill())
    assert reg.select(_req("x")) is None


# ── Statistics ────────────────────────────────────────────────────────────────

def test_record_use_increments():
    reg = SkillRegistry()
    reg.register(_make_skill("s"))
    reg.record_use("s", True, 0.01)
    stats = reg.get_stats("s")
    assert stats["uses"] == 1
    assert stats["failures"] == 0


def test_record_use_failure():
    reg = SkillRegistry()
    reg.register(_make_skill("s"))
    reg.record_use("s", False, 0.05)
    assert reg.get_stats("s")["failures"] == 1


def test_record_use_unknown_skill_is_noop():
    reg = SkillRegistry()
    reg.record_use("ghost", True, 0.1)  # should not raise


# ── Listing ───────────────────────────────────────────────────────────────────

def test_list_skills_empty():
    assert SkillRegistry().list_skills() == []


def test_list_skills_includes_metadata():
    reg = SkillRegistry()
    reg.register(_make_skill("vis", caps=[SkillCapability.VISION]))
    items = reg.list_skills()
    assert len(items) == 1
    assert items[0]["name"] == "vis"
    assert "healthy" in items[0]
    assert "uses" in items[0]


# ── Validation ────────────────────────────────────────────────────────────────

def test_validate_healthy_skill():
    reg = SkillRegistry()
    reg.register(_make_skill("ok"))
    result = reg.validate()
    assert result["ok"] is True
    assert "ok" in result["healthy"]


def test_validate_unhealthy_skill():
    reg = SkillRegistry()
    reg.register(_make_skill("broken", health=False))
    result = reg.validate()
    assert "broken" in result["unhealthy"]
