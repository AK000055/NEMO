"""
tests/test_model_routing_request.py
=====================================
Tests for ModelRoutingRequest — validation, defaults, factory, edge cases.
"""
import pytest
from core.models.capabilities import ModelCapability
from core.model_routing.request import ModelRoutingRequest, RoutingRequestError


class TestModelRoutingRequestDefaults:
    def test_default_request_has_empty_required_capabilities(self):
        req = ModelRoutingRequest()
        assert req.required_capabilities == frozenset()

    def test_default_offline_required_is_false(self):
        req = ModelRoutingRequest()
        assert req.offline_required is False

    def test_default_allow_experimental_is_false(self):
        req = ModelRoutingRequest()
        assert req.allow_experimental is False

    def test_default_max_fallback_attempts_is_2(self):
        req = ModelRoutingRequest()
        assert req.max_fallback_attempts == 2

    def test_default_preferences_are_0_5(self):
        req = ModelRoutingRequest()
        assert req.latency_preference == 0.5
        assert req.quality_preference == 0.5
        assert req.cost_preference    == 0.5

    def test_request_id_is_auto_generated(self):
        r1 = ModelRoutingRequest()
        r2 = ModelRoutingRequest()
        assert r1.request_id != r2.request_id

    def test_frozen_immutable(self):
        req = ModelRoutingRequest()
        with pytest.raises((AttributeError, TypeError)):
            req.offline_required = True  # type: ignore[misc]


class TestModelRoutingRequestBuild:
    def test_build_with_required_capabilities(self):
        req = ModelRoutingRequest.build(
            required_capabilities=[ModelCapability.CODING],
        )
        assert ModelCapability.CODING in req.required_capabilities

    def test_build_accepts_set_and_frozenset(self):
        req_set     = ModelRoutingRequest.build(required_capabilities={ModelCapability.CODING})
        req_frozen  = ModelRoutingRequest.build(required_capabilities=frozenset({ModelCapability.CODING}))
        assert req_set.required_capabilities == req_frozen.required_capabilities

    def test_build_normalizes_provider_names_to_lowercase(self):
        req = ModelRoutingRequest.build(excluded_providers=["NVIDIA", "Gemini"])
        assert "nvidia" in req.excluded_providers
        assert "gemini" in req.excluded_providers

    def test_build_preferred_providers_preserves_order(self):
        req = ModelRoutingRequest.build(preferred_providers=["gemini", "nvidia"])
        assert req.preferred_providers == ("gemini", "nvidia")

    def test_build_with_offline_required(self):
        req = ModelRoutingRequest.build(offline_required=True, privacy_sensitive=True)
        assert req.offline_required is True
        assert req.privacy_sensitive is True

    def test_build_with_minimum_context_window(self):
        req = ModelRoutingRequest.build(minimum_context_window=64_000)
        assert req.minimum_context_window == 64_000

    def test_build_with_requires_tools(self):
        req = ModelRoutingRequest.build(requires_tools=True)
        assert req.requires_tools is True

    def test_build_with_custom_request_id(self):
        req = ModelRoutingRequest.build(request_id="test-123")
        assert req.request_id == "test-123"

    def test_build_with_empty_collections(self):
        req = ModelRoutingRequest.build(
            required_capabilities=[],
            excluded_providers=[],
        )
        assert req.required_capabilities == frozenset()
        assert req.excluded_providers    == frozenset()

    def test_build_metadata_allowed(self):
        req = ModelRoutingRequest.build(metadata={"task": "smoke-test", "trace_id": "abc"})
        assert req.metadata["task"] == "smoke-test"


class TestModelRoutingRequestValidation:
    def test_invalid_preference_value_raises(self):
        with pytest.raises(RoutingRequestError, match="latency_preference"):
            ModelRoutingRequest.build(latency_preference=1.5)

    def test_negative_preference_raises(self):
        with pytest.raises(RoutingRequestError, match="quality_preference"):
            ModelRoutingRequest.build(quality_preference=-0.1)

    def test_invalid_max_fallback_raises(self):
        with pytest.raises(RoutingRequestError, match="max_fallback_attempts"):
            ModelRoutingRequest.build(max_fallback_attempts=11)

    def test_negative_context_window_raises(self):
        with pytest.raises(RoutingRequestError, match="minimum_context_window"):
            ModelRoutingRequest.build(minimum_context_window=-1)

    def test_required_and_excluded_overlap_raises(self):
        with pytest.raises(RoutingRequestError, match="overlap"):
            ModelRoutingRequest.build(
                required_capabilities=[ModelCapability.CODING],
                excluded_capabilities=[ModelCapability.CODING],
            )

    def test_secret_in_metadata_raises(self):
        with pytest.raises(RoutingRequestError, match="secret"):
            ModelRoutingRequest.build(metadata={"api_key": "sk-abc123"})

    def test_unknown_capability_raises(self):
        with pytest.raises(RoutingRequestError, match="ModelCapability"):
            ModelRoutingRequest.build(required_capabilities=["NOT_A_CAPABILITY"])

    def test_string_excluded_providers_raises(self):
        with pytest.raises(RoutingRequestError, match="must be a collection"):
            ModelRoutingRequest.build(excluded_providers="nvidia")

    def test_max_fallback_at_boundary_0(self):
        req = ModelRoutingRequest.build(max_fallback_attempts=0)
        assert req.max_fallback_attempts == 0

    def test_max_fallback_at_boundary_10(self):
        req = ModelRoutingRequest.build(max_fallback_attempts=10)
        assert req.max_fallback_attempts == 10


class TestModelRoutingRequestSerialization:
    def test_to_dict_is_json_serializable(self):
        import json
        req = ModelRoutingRequest.build(
            required_capabilities=[ModelCapability.CODING],
            offline_required=True,
        )
        d = req.to_dict()
        serialized = json.dumps(d)
        assert "CODING" in serialized

    def test_to_dict_no_secrets(self):
        req = ModelRoutingRequest.build(metadata={"trace": "x"})
        d = req.to_dict()
        assert "metadata" not in d or "api_key" not in str(d)

    def test_to_dict_contains_required_fields(self):
        req = ModelRoutingRequest()
        d = req.to_dict()
        for key in ("request_id", "required_capabilities", "offline_required",
                    "max_fallback_attempts", "latency_preference"):
            assert key in d

    def test_repr_contains_key_info(self):
        req = ModelRoutingRequest.build(
            required_capabilities=[ModelCapability.VISION],
            offline_required=True,
        )
        r = repr(req)
        assert "VISION" in r
        assert "offline=True" in r
