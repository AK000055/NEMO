"""
tests/test_cognitive_thinking_profiles.py
==========================================
Tests for ThinkingProfile and StrategyType independence.

Verifies:
- ThinkingProfile has exactly 5 values
- StrategyType has exactly 7 values
- No value string overlap between them
- Each profile has a label() and description()
- Each strategy type has a label()
"""
import pytest

from core.cognitive.thinking_profiles import ThinkingProfile
from core.cognitive.strategy import StrategyType


EXPECTED_PROFILES  = {"fast", "balanced", "analytical", "coding", "creative"}
EXPECTED_STRATEGIES = {"direct", "system", "memory", "research", "planning", "vision", "hybrid"}


class TestThinkingProfile:
    def test_count(self):
        assert len(ThinkingProfile) == 5

    def test_all_values_present(self):
        values = {p.value for p in ThinkingProfile}
        assert values == EXPECTED_PROFILES

    def test_label_returns_string(self):
        for profile in ThinkingProfile:
            lbl = profile.label()
            assert isinstance(lbl, str) and lbl

    def test_description_returns_string(self):
        for profile in ThinkingProfile:
            desc = profile.description()
            assert isinstance(desc, str) and len(desc) > 10

    def test_is_str_enum(self):
        assert ThinkingProfile.FAST == "fast"
        assert ThinkingProfile.BALANCED == "balanced"

    def test_fast(self):
        assert ThinkingProfile.FAST.value == "fast"

    def test_analytical(self):
        assert ThinkingProfile.ANALYTICAL.value == "analytical"


class TestStrategyType:
    def test_count(self):
        assert len(StrategyType) == 7

    def test_all_values_present(self):
        values = {s.value for s in StrategyType}
        assert values == EXPECTED_STRATEGIES

    def test_label_returns_string(self):
        for stype in StrategyType:
            lbl = stype.label()
            assert isinstance(lbl, str) and lbl

    def test_is_str_enum(self):
        assert StrategyType.DIRECT  == "direct"
        assert StrategyType.SYSTEM  == "system"
        assert StrategyType.HYBRID  == "hybrid"
        assert StrategyType.RESEARCH == "research"

    def test_planning(self):
        assert StrategyType.PLANNING.value == "planning"

    def test_vision(self):
        assert StrategyType.VISION.value == "vision"

    def test_memory(self):
        assert StrategyType.MEMORY.value == "memory"


class TestIndependence:
    """ThinkingProfile and StrategyType must have no overlapping string values."""

    def test_no_value_overlap(self):
        profile_values   = {p.value for p in ThinkingProfile}
        strategy_values  = {s.value for s in StrategyType}
        overlap          = profile_values & strategy_values
        assert not overlap, (
            f"ThinkingProfile and StrategyType share values: {overlap}"
        )

    def test_research_is_strategy_not_profile(self):
        # research must be a StrategyType, NOT a ThinkingProfile
        assert StrategyType.RESEARCH.value == "research"
        with pytest.raises((ValueError, KeyError)):
            ThinkingProfile("research")

    def test_planning_is_strategy_not_profile(self):
        assert StrategyType.PLANNING.value == "planning"
        with pytest.raises((ValueError, KeyError)):
            ThinkingProfile("planning")

    def test_vision_is_strategy_not_profile(self):
        assert StrategyType.VISION.value == "vision"
        with pytest.raises((ValueError, KeyError)):
            ThinkingProfile("vision")

    def test_system_is_strategy_not_profile(self):
        assert StrategyType.SYSTEM.value == "system"
        with pytest.raises((ValueError, KeyError)):
            ThinkingProfile("system")
