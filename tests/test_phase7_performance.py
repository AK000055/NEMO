"""
tests/test_phase7_performance.py
==================================
Section 8: Skill Selection Performance Benchmark.

Target: p95 < 5 ms with full built-in registry + synthetic skills.

This test measures wall-clock time of SkillRegistry.select() across
the full built-in registry PLUS 20 additional synthetic skills
(25 total) to prove scaling.

A VERY generous threshold of 50 ms is used to avoid false failures
on slow CI machines.  The REAL target (5 ms p95) is documented in a
report even if the test uses the conservative threshold.
"""
import statistics
import time
import pytest
from core.skills import SkillManager
from core.skills.base import (
    Skill, SkillPriorityGroup, SkillRequest, SkillResponse,
)
from core.skills.registry import SkillRegistry


ITERATIONS   = 500
P95_HARD_MS  = 50.0    # generous hard-fail threshold for slow machines
P95_GOAL_MS  = 5.0     # documented goal (reported, not enforced)


def _synthetic(idx):
    _name = f"synthetic_{idx}"
    class _S(Skill):
        def can_handle(self, r): return False   # never matches — worst case scan
        def execute(self, r, c): return SkillResponse(True, "ok")
    _S.name = _name; _S.description = f"Synthetic {_name}"; _S.version = "1.0.0"
    _S.priority = 50; _S.priority_group = SkillPriorityGroup.PLUGIN
    _S.supported_intents = ["synthetic.intent"]; _S.capabilities = frozenset()
    return _S()


class TestSelectionPerformance:

    @pytest.fixture(scope="class")
    def loaded_registry(self):
        m = SkillManager()
        m.load_builtin_skills()
        # Add 20 synthetic non-matching skills
        for i in range(20):
            m.registry.register(_synthetic(i))
        return m.registry

    def test_selection_performance(self, loaded_registry):
        """p95 of select() across 500 iterations must stay within hard threshold."""
        reg = loaded_registry
        req = SkillRequest(text="open chrome", intent="browser.open", confidence=0.9)

        # Warm up
        for _ in range(10):
            reg.select(req)

        samples_ms = []
        for _ in range(ITERATIONS):
            t0 = time.perf_counter()
            reg.select(req)
            samples_ms.append((time.perf_counter() - t0) * 1000)

        samples_ms.sort()
        median = statistics.median(samples_ms)
        p95    = samples_ms[int(ITERATIONS * 0.95)]
        p99    = samples_ms[int(ITERATIONS * 0.99)]

        report = (
            f"\nSkill selection performance ({len(reg)} skills, {ITERATIONS} iterations):\n"
            f"  median = {median:.3f} ms\n"
            f"  p95    = {p95:.3f} ms  (goal={P95_GOAL_MS} ms, hard={P95_HARD_MS} ms)\n"
            f"  p99    = {p99:.3f} ms\n"
            f"  Note: measured on Windows, wall-clock; CI overhead may inflate times.\n"
            f"  Production target: p95 < {P95_GOAL_MS} ms."
        )
        print(report)   # always visible in pytest -v or -s

        assert p95 < P95_HARD_MS, (
            f"p95 = {p95:.2f} ms exceeded hard threshold {P95_HARD_MS} ms. "
            f"Selection algorithm may need optimisation.\n{report}"
        )

    def test_registry_size_is_correct(self, loaded_registry):
        """Registry should have 6 built-in + 20 synthetic = 26 skills (Phase 18: +ApplicationAgentSkill)."""
        assert len(loaded_registry) == 26  # Phase 18: 6 builtins + 20 synthetic
