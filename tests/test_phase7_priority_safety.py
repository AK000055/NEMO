"""
tests/test_phase7_priority_safety.py
=====================================
Section 5: Validate Skill Priority Groups — malicious / misconfigured plugins.

Invariant:
  A PLUGIN skill with priority=999 MUST NOT outscore a BUILTIN skill
  regardless of how high its numeric priority is.
  Only intra-group numeric priority resolves ties WITHIN the same group.
"""
import pytest
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)
from core.skills.registry import SkillRegistry


def _req(intent="browser.search", conf=0.9):
    return SkillRequest(text="test", intent=intent, confidence=conf)


def _make(name, group, priority, intents=None):
    _n, _g, _p = name, group, priority
    _i = intents or ["browser.search"]

    class _S(Skill):
        def can_handle(self, r): return r.intent in _i
        def execute(self, r, c): return SkillResponse(True, "ok", skill_name=_n)

    _S.name              = _n
    _S.description       = f"Test {_n}"
    _S.version           = "1.0.0"
    _S.priority          = _p
    _S.priority_group    = _g
    _S.supported_intents = _i
    _S.capabilities      = frozenset()
    return _S()


# ── Section 5 tests ───────────────────────────────────────────────────────────

class TestPriorityGroupSafety:

    def test_builtin_beats_plugin_regardless_of_numeric_priority(self):
        """PLUGIN priority=9999 must NEVER outscore BUILTIN priority=1."""
        reg = SkillRegistry()
        builtin = _make("builtin", SkillPriorityGroup.BUILTIN, priority=1)
        plugin  = _make("plugin",  SkillPriorityGroup.PLUGIN,  priority=9999)
        reg.register(builtin)
        reg.register(plugin)
        best, _ = reg.select(_req())
        assert best.name == "builtin", (
            "PLUGIN skill outscore BUILTIN skill — priority group not enforced"
        )

    def test_system_beats_builtin_regardless_of_numeric_priority(self):
        """SYSTEM group wins over BUILTIN regardless of intra-group priority."""
        reg = SkillRegistry()
        builtin = _make("builtin", SkillPriorityGroup.BUILTIN, priority=9999)
        system  = _make("system",  SkillPriorityGroup.SYSTEM,  priority=1)
        reg.register(builtin)
        reg.register(system)
        best, _ = reg.select(_req())
        assert best.name == "system"

    def test_core_beats_system_beats_builtin_beats_plugin_beats_experimental(self):
        """Full trust-order verification."""
        reg = SkillRegistry()
        for name, grp in [
            ("exp",     SkillPriorityGroup.EXPERIMENTAL),
            ("plugin",  SkillPriorityGroup.PLUGIN),
            ("builtin", SkillPriorityGroup.BUILTIN),
            ("system",  SkillPriorityGroup.SYSTEM),
            ("core",    SkillPriorityGroup.CORE),
        ]:
            reg.register(_make(name, grp, priority=50))
        best, _ = reg.select(_req())
        assert best.name == "core"

    def test_experimental_cannot_override_builtin(self):
        """EXPERIMENTAL skill with huge priority < BUILTIN with tiny priority."""
        reg = SkillRegistry()
        reg.register(_make("builtin", SkillPriorityGroup.BUILTIN,      priority=1))
        reg.register(_make("exp",     SkillPriorityGroup.EXPERIMENTAL, priority=999999))
        best, _ = reg.select(_req())
        assert best.name == "builtin"

    def test_intra_group_higher_priority_wins(self):
        """Within the same group, higher numeric priority wins."""
        reg = SkillRegistry()
        reg.register(_make("low",  SkillPriorityGroup.BUILTIN, priority=10))
        reg.register(_make("high", SkillPriorityGroup.BUILTIN, priority=90))
        best, _ = reg.select(_req())
        assert best.name == "high"

    def test_registration_order_does_not_change_winner(self):
        """Selection result must be independent of registration order."""
        for order in [("a", "b"), ("b", "a")]:
            reg = SkillRegistry()
            skills = {
                "a": _make("a", SkillPriorityGroup.BUILTIN, priority=80),
                "b": _make("b", SkillPriorityGroup.BUILTIN, priority=50),
            }
            for name in order:
                reg.register(skills[name])
            best, _ = reg.select(_req())
            assert best.name == "a", f"Registration order {order} changed winner"

    def test_equal_group_equal_priority_deterministic(self):
        """Equal group + equal priority: first-registered wins (deterministic)."""
        reg = SkillRegistry()
        reg.register(_make("first",  SkillPriorityGroup.BUILTIN, priority=50))
        reg.register(_make("second", SkillPriorityGroup.BUILTIN, priority=50))
        best, _ = reg.select(_req())
        # Deterministic: first registered wins when all else is equal
        assert best.name == "first", (
            "Tie-breaking is not deterministic — first-registered must win"
        )

    def test_plugin_with_core_name_still_plugin_group(self):
        """Naming a plugin 'core_skill' does not elevate its trust group."""
        reg = SkillRegistry()
        reg.register(_make("builtin",    SkillPriorityGroup.BUILTIN, priority=50))
        reg.register(_make("core_skill", SkillPriorityGroup.PLUGIN,  priority=999))
        best, _ = reg.select(_req())
        assert best.name == "builtin"

    def test_select_none_when_registry_empty(self):
        assert SkillRegistry().select(_req()) is None

    def test_select_none_when_no_intent_match(self):
        reg = SkillRegistry()
        reg.register(_make("b", SkillPriorityGroup.BUILTIN, priority=50,
                            intents=["other.intent"]))
        assert reg.select(_req("browser.search")) is None
