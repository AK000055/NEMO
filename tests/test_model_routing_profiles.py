"""
tests/test_model_routing_profiles.py
=====================================
Tests for RoutingProfile — all 10 profiles produce valid ModelRoutingRequests.
"""
import pytest
from core.model_routing.profiles import RoutingProfile, build_request_for_profile, ROUTING_PROFILES
from core.model_routing.request import ModelRoutingRequest
from core.model_routing.capability_map import TASK_CAPABILITY_MAP, task_to_profile
from core.models.capabilities import ModelCapability


class TestRoutingProfileEnum:
    def test_exactly_10_profiles(self):
        assert len(list(RoutingProfile)) == 10

    def test_all_expected_profiles_exist(self):
        expected = {
            "general", "coding", "reasoning", "planning", "long_context",
            "tool_use", "summarization", "vision", "document_understanding", "offline",
        }
        actual = {p.value for p in RoutingProfile}
        assert expected == actual

    def test_str_returns_value(self):
        assert str(RoutingProfile.CODING) == "coding"


class TestBuildRequestForProfile:
    """All profiles must produce valid, complete ModelRoutingRequests."""

    @pytest.mark.parametrize("profile", list(RoutingProfile))
    def test_all_profiles_produce_valid_request(self, profile):
        req = build_request_for_profile(profile)
        assert isinstance(req, ModelRoutingRequest)

    def test_general_requires_general_chat(self):
        req = build_request_for_profile(RoutingProfile.GENERAL)
        assert ModelCapability.GENERAL_CHAT in req.required_capabilities

    def test_coding_requires_coding(self):
        req = build_request_for_profile(RoutingProfile.CODING)
        assert ModelCapability.CODING in req.required_capabilities

    def test_reasoning_requires_reasoning(self):
        req = build_request_for_profile(RoutingProfile.REASONING)
        assert ModelCapability.REASONING in req.required_capabilities

    def test_planning_requires_planning(self):
        req = build_request_for_profile(RoutingProfile.PLANNING)
        assert ModelCapability.PLANNING in req.required_capabilities

    def test_long_context_has_minimum_context_window(self):
        req = build_request_for_profile(RoutingProfile.LONG_CONTEXT)
        assert req.minimum_context_window is not None
        assert req.minimum_context_window >= 64_000

    def test_tool_use_requires_tools(self):
        req = build_request_for_profile(RoutingProfile.TOOL_USE)
        assert req.requires_tools is True
        assert ModelCapability.TOOL_USE in req.required_capabilities

    def test_summarization_requires_summarization(self):
        req = build_request_for_profile(RoutingProfile.SUMMARIZATION)
        assert ModelCapability.SUMMARIZATION in req.required_capabilities

    def test_vision_requires_image_modality(self):
        req = build_request_for_profile(RoutingProfile.VISION)
        assert ModelCapability.VISION in req.required_capabilities
        assert "image" in req.required_modalities

    def test_document_requires_document_understanding(self):
        req = build_request_for_profile(RoutingProfile.DOCUMENT_UNDERSTANDING)
        assert ModelCapability.DOCUMENT_UNDERSTANDING in req.required_capabilities

    def test_offline_requires_offline_required(self):
        req = build_request_for_profile(RoutingProfile.OFFLINE)
        assert req.offline_required is True
        assert req.privacy_sensitive is True

    def test_overrides_are_applied(self):
        req = build_request_for_profile(
            RoutingProfile.GENERAL,
            max_fallback_attempts=0,
            allow_experimental=True,
        )
        assert req.max_fallback_attempts == 0
        assert req.allow_experimental    is True

    def test_no_model_ids_hardcoded(self):
        for profile in RoutingProfile:
            req = build_request_for_profile(profile)
            assert len(req.preferred_models) == 0, (
                f"Profile {profile.value} has hardcoded preferred_models: {req.preferred_models}"
            )


class TestRoutingProfilesRegistry:
    def test_routing_profiles_has_all_profile_keys(self):
        expected = {p.value for p in RoutingProfile}
        assert set(ROUTING_PROFILES.keys()) == expected

    def test_routing_profiles_specs_are_dicts(self):
        for key, spec in ROUTING_PROFILES.items():
            assert isinstance(spec, dict), f"Profile {key} spec is not a dict"


class TestTaskCapabilityMap:
    def test_task_capability_map_is_nonempty(self):
        assert len(TASK_CAPABILITY_MAP) > 0

    def test_all_values_are_routing_profiles(self):
        for key, val in TASK_CAPABILITY_MAP.items():
            assert isinstance(val, RoutingProfile), (
                f"TASK_CAPABILITY_MAP[{key!r}] = {val!r} is not a RoutingProfile"
            )

    def test_coding_maps_to_coding(self):
        assert task_to_profile("coding") == RoutingProfile.CODING

    def test_vision_describe_maps_to_vision(self):
        assert task_to_profile("vision.describe") == RoutingProfile.VISION

    def test_offline_maps_to_offline(self):
        assert task_to_profile("offline") == RoutingProfile.OFFLINE

    def test_unknown_maps_to_general(self):
        assert task_to_profile("unknown") == RoutingProfile.GENERAL
        assert task_to_profile("nonexistent_task") == RoutingProfile.GENERAL
        assert task_to_profile("") == RoutingProfile.GENERAL

    def test_prefix_match_coding_subtask(self):
        # "coding.something_new" should prefix-match "coding" → CODING
        assert task_to_profile("coding.something_new") == RoutingProfile.CODING

    def test_prefix_match_vision_subtask(self):
        assert task_to_profile("vision.new_capability") == RoutingProfile.VISION

    def test_case_insensitive(self):
        assert task_to_profile("CODING") == RoutingProfile.CODING
        assert task_to_profile("Planning") == RoutingProfile.PLANNING
