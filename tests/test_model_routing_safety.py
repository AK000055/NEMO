"""
tests/test_model_routing_safety.py
=====================================
Safety tests for Phase 8B Model Routing:
  - OFFLINE constraint cannot be bypassed by scoring
  - No API keys in routing metadata
  - No duplicate candidates in fallback
  - Side-effect actions are not re-sent by fallback
  - Routing decisions are explainable
  - Hard filters always take precedence over scores
"""
import pytest
from unittest.mock import MagicMock
from core.models.capabilities import ModelCapability
from core.models.descriptor import ModelDescriptor
from core.models.registry import ModelRegistry
from core.model_routing.request import ModelRoutingRequest, RoutingRequestError
from core.model_routing.policy import SelectionPolicy
from core.model_routing.reliability import ModelPerformanceStore
from core.model_routing.router import ModelRouter
from core.model_routing.profiles import RoutingProfile, build_request_for_profile

_OFFLINE_PROVIDERS = frozenset({"ollama"})
_CLOUD_PROVIDERS   = frozenset({"gemini", "nvidia", "openai", "claude"})


def _make_desc(
    provider: str,
    model_id: str,
    caps: frozenset = None,
    priority: int = 1,
    context_window: int = 128_000,
) -> ModelDescriptor:
    return ModelDescriptor(
        model_id     = model_id,
        display_name = model_id,
        provider     = provider,
        capabilities = caps or frozenset({ModelCapability.GENERAL_CHAT}),
        priority     = priority,
        context_window = context_window,
    )


def _make_router(descs, providers=None):
    registry = ModelRegistry()
    for d in descs:
        try:
            registry.register(d)
        except ValueError:
            pass
    perf = ModelPerformanceStore()
    policy = SelectionPolicy(performance_store=perf)
    if providers is None:
        providers = {d.provider: MagicMock() for d in descs}
        for p in providers.values():
            p.is_available.return_value = True
            p.get_status.return_value   = {"health_state": "READY"}
    return ModelRouter(registry=registry, policy=policy, perf_store=perf,
                       provider_instances=providers)


class TestOfflineConstraintSafety:
    def test_offline_required_excludes_all_cloud_providers(self):
        """offline_required=True must ALWAYS exclude cloud providers regardless of score."""
        descs = [
            _make_desc("gemini", "gemini-flash",  priority=1),
            _make_desc("nvidia", "llama-70b",     priority=1),
            _make_desc("openai", "gpt-4o",        priority=1),
            _make_desc("claude", "claude-3",      priority=1),
        ]
        providers = {name: MagicMock() for name in ["gemini", "nvidia", "openai", "claude"]}
        for p in providers.values():
            p.is_available.return_value = True
            p.get_status.return_value   = {"health_state": "READY"}

        request = ModelRoutingRequest.build(offline_required=True)
        policy  = SelectionPolicy(
            # Make scoring maximally biased towards cloud providers
            weights={
                "capability":       0.0,
                "provider_health": 1000.0,
                "priority":        1000.0,
                "preference":         0.0,
                "reliability":        0.0,
                "latency":            0.0,
                "cost":               0.0,
            }
        )
        perf     = ModelPerformanceStore()
        registry = ModelRegistry()
        for d in descs:
            registry.register(d)
        router = ModelRouter(
            registry=registry, policy=policy, perf_store=perf,
            provider_instances=providers
        )

        result = router.route(request)
        # Must fail — all cloud providers excluded by hard filter
        assert result.success is False, (
            f"offline_required=True allowed cloud selection: {result.provider}/{result.model_id}"
        )

    def test_offline_profile_has_offline_required_true(self):
        req = build_request_for_profile(RoutingProfile.OFFLINE)
        assert req.offline_required is True

    def test_high_score_cannot_bypass_excluded_provider(self):
        """Even with max scoring, excluded_providers must block selection."""
        descs = [_make_desc("nvidia", "llama-70b")]
        providers = {"nvidia": MagicMock()}
        providers["nvidia"].is_available.return_value = True
        providers["nvidia"].get_status.return_value   = {"health_state": "READY"}

        request = ModelRoutingRequest.build(
            excluded_providers   = ["nvidia"],
            preferred_providers  = ["nvidia"],  # contradiction — excluded must win
            preferred_models     = ["llama-70b"],
        )
        router = _make_router(descs, providers)
        result = router.route(request)
        assert result.success is False, "excluded_providers was bypassed by preferred_providers"

    def test_excluded_model_cannot_be_selected_regardless_of_score(self):
        descs = [_make_desc("gemini", "model-a"), _make_desc("gemini", "model-b", priority=10)]
        request = ModelRoutingRequest.build(
            excluded_models  = ["model-a"],
            preferred_models = ["model-a"],  # contradiction — excluded must win
        )
        providers = {
            "gemini": MagicMock(),
        }
        providers["gemini"].is_available.return_value = True
        providers["gemini"].get_status.return_value   = {"health_state": "READY"}
        router = _make_router(descs, providers)
        result = router.route(request)
        if result.success:
            assert result.model_id != "model-a", "excluded model was selected"


class TestNoSecretsInRouting:
    def test_metadata_api_key_rejected(self):
        with pytest.raises(RoutingRequestError, match="secret"):
            ModelRoutingRequest.build(metadata={"api_key": "nvapi-abcdef"})

    def test_metadata_secret_field_rejected(self):
        with pytest.raises(RoutingRequestError, match="secret"):
            ModelRoutingRequest.build(metadata={"secret": "my-secret-value"})

    def test_metadata_bearer_field_rejected(self):
        with pytest.raises(RoutingRequestError, match="secret"):
            ModelRoutingRequest.build(metadata={"bearer_token": "some-token"})

    def test_metadata_normal_fields_allowed(self):
        req = ModelRoutingRequest.build(metadata={
            "trace_id": "trace-001",
            "user_tier": "enterprise",
            "task": "coding",
        })
        assert req.metadata["trace_id"] == "trace-001"

    def test_routing_result_failure_sanitizes_secret(self):
        from core.model_routing.result import ModelRoutingResult
        res = ModelRoutingResult.failure(reason="Error: nvapi-ABC12345678DEF")
        assert "nvapi-ABC" not in res.reason
        assert "REDACTED" in res.reason


class TestNoDuplicateFallbacks:
    def test_fallback_candidates_no_duplicates(self):
        descs = [_make_desc("gemini", f"model-{i}", priority=i+1) for i in range(6)]
        request = ModelRoutingRequest.build(max_fallback_attempts=5)
        router  = _make_router(descs)
        result  = router.route(request)
        seen = set()
        all_candidates = [(result.provider, result.model_id)]
        for fc in result.fallback_candidates:
            all_candidates.append((fc.provider, fc.model_id))
        for key in all_candidates:
            assert key not in seen, f"Duplicate candidate: {key}"
            seen.add(key)


class TestSideEffectSafety:
    def test_side_effect_action_not_retried_on_fallback(self):
        """
        Destructive/side-effect actions must not be replayed by fallback.
        Simulated by verifying that inference_fn is called exactly once
        when max_fallback_attempts=0 (caller opt-out of fallback).
        """
        descs = [
            _make_desc("gemini", "primary-model",  priority=1),
            _make_desc("gemini", "fallback-model", priority=2),
        ]
        router = _make_router(descs)
        call_log = []

        def side_effect_fn(provider, model_id, prompt):
            call_log.append(model_id)
            raise RuntimeError("primary side-effect failed")

        request = ModelRoutingRequest.build(max_fallback_attempts=0)
        response, result = router.execute_routed(request, side_effect_fn, "DELETE /api/resource")
        # With max_fallback_attempts=0, only primary was attempted
        assert call_log == ["primary-model"]
        assert "[ROUTER ERROR]" in response


class TestExplainability:
    def test_explain_routing_returns_string(self):
        descs = [_make_desc("gemini", "gemini-flash")]
        router = _make_router(descs)
        explanation = router.explain_routing(ModelRoutingRequest())
        assert isinstance(explanation, str)

    def test_explain_routing_contains_score(self):
        descs = [_make_desc("gemini", "gemini-flash")]
        router = _make_router(descs)
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "score" in explanation.lower()

    def test_explain_routing_contains_selected_or_failed(self):
        descs = [_make_desc("gemini", "gemini-flash")]
        router = _make_router(descs)
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "SELECTED" in explanation or "FAILED" in explanation

    def test_explain_routing_with_rejected_shows_reasons(self):
        descs = [_make_desc("gemini", "m-disabled", priority=1)]
        descs[0] = ModelDescriptor(
            model_id="m-disabled",
            display_name="m-disabled",
            provider="gemini",
            capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
            enabled=False,
        )
        router = _make_router(descs)
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "Rejected" in explanation or "rejected" in explanation

    def test_route_result_has_nonempty_reason(self):
        descs = [_make_desc("gemini", "gemini-flash")]
        router = _make_router(descs)
        result = router.route(ModelRoutingRequest())
        assert result.reason.strip() != ""

    def test_failure_result_has_nonempty_reason(self):
        registry = ModelRegistry()
        perf = ModelPerformanceStore()
        policy = SelectionPolicy()
        router = ModelRouter(registry=registry, policy=policy, perf_store=perf)
        result = router.route(ModelRoutingRequest())
        assert result.reason.strip() != ""


class TestHardFiltersAlwaysPrecedeScoring:
    def test_disabled_model_never_selected_despite_max_score(self):
        """A disabled model must NEVER be selected even with all other models absent."""
        descs = [ModelDescriptor(
            model_id="disabled-star",
            display_name="disabled-star",
            provider="gemini",
            capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
            enabled=False,
        )]
        router = _make_router(descs)
        result = router.route(ModelRoutingRequest())
        assert result.success is False

    def test_required_capability_missing_always_rejects(self):
        descs = [_make_desc("gemini", "vision-model",
                             caps=frozenset({ModelCapability.VISION}), priority=1)]
        request = ModelRoutingRequest.build(
            required_capabilities=[ModelCapability.CODING],
        )
        router = _make_router(descs)
        result = router.route(request)
        assert result.success is False
        assert "CODING" in result.reason or "CODING" in str(result.rejected_candidates)
