"""
tests/test_phase7_metrics.py
================================
Section 14: Validate Exact Metric Values.

Metrics must be exact counts, not just non-zero.
"""
import pytest
from core.skills.registry import SkillRegistry
from core.skills.base import (
    Skill, SkillPriorityGroup, SkillRequest, SkillResponse,
)


def _req(intent="browser.search", conf=0.9):
    return SkillRequest(text="test", intent=intent, confidence=conf)


def _make_skill(name, succeed=True):
    _n = name; _s = succeed
    class _S(Skill):
        def can_handle(self, r): return True
        def execute(self, r, c):
            return SkillResponse(_s, "ok" if _s else "fail", skill_name=_n)
    _S.name = _n; _S.description = f"T {_n}"; _S.version = "1.0.0"
    _S.priority = 50; _S.priority_group = SkillPriorityGroup.BUILTIN
    _S.supported_intents = ["browser.search"]; _S.capabilities = frozenset()
    return _S()


class TestExactMetrics:

    def test_initial_stats_all_zero(self):
        """Newly registered skill must have zero uses, failures, latency."""
        reg = SkillRegistry()
        reg.register(_make_skill("fresh"))
        stats = reg.get_stats("fresh")
        assert stats["uses"]          == 0
        assert stats["failures"]      == 0
        assert stats["total_latency"] == 0.0

    def test_record_use_increments_exactly_once(self):
        reg = SkillRegistry()
        reg.register(_make_skill("s1"))
        reg.record_use("s1", success=True, latency_s=0.05)
        stats = reg.get_stats("s1")
        assert stats["uses"]     == 1
        assert stats["failures"] == 0

    def test_record_failure_increments_exactly_once(self):
        reg = SkillRegistry()
        reg.register(_make_skill("s2"))
        reg.record_use("s2", success=False, latency_s=0.01)
        stats = reg.get_stats("s2")
        assert stats["uses"]     == 1
        assert stats["failures"] == 1

    def test_record_multiple_uses_exact_counts(self):
        reg = SkillRegistry()
        reg.register(_make_skill("s3"))
        reg.record_use("s3", success=True,  latency_s=0.01)
        reg.record_use("s3", success=True,  latency_s=0.02)
        reg.record_use("s3", success=False, latency_s=0.03)
        reg.record_use("s3", success=True,  latency_s=0.01)
        stats = reg.get_stats("s3")
        assert stats["uses"]          == 4
        assert stats["failures"]      == 1
        assert abs(stats["total_latency"] - 0.07) < 1e-9

    def test_failed_selection_does_not_increment_uses(self):
        """A skill that does not match a request must not have uses incremented."""
        reg = SkillRegistry()
        reg.register(_make_skill("s4"))
        req = SkillRequest(text="test", intent="totally.different", confidence=0.9)
        # Override can_handle to return False
        reg._skills["s4"].can_handle = lambda r: False
        result = reg.select(req)
        assert result is None
        assert reg.get_stats("s4")["uses"] == 0

    def test_unknown_skill_record_is_noop(self):
        """Recording use for a nonexistent skill must not raise."""
        reg = SkillRegistry()
        reg.record_use("does_not_exist", success=True, latency_s=0.1)
        # Must not raise, stats dict unchanged

    def test_avg_latency_ms_correct(self):
        reg = SkillRegistry()
        reg.register(_make_skill("lat"))
        reg.record_use("lat", success=True, latency_s=0.010)
        reg.record_use("lat", success=True, latency_s=0.030)
        listing = {s["name"]: s for s in reg.list_skills()}
        # avg = (10ms + 30ms) / 2 = 20ms
        assert abs(listing["lat"]["avg_latency_ms"] - 20.0) < 0.1

    def test_reload_resets_registry_stats(self):
        """After transactional reload, new registry has zero stats."""
        from core.skills.manager import SkillManager
        m = SkillManager()
        m.load_builtin_skills()
        m.registry.record_use("browser", success=True, latency_s=0.01)
        assert m.registry.get_stats("browser")["uses"] == 1

        m.reload()
        # New registry — stats start fresh
        assert m.registry.get_stats("browser")["uses"] == 0
