"""
tests/test_model_router.py
===========================
Tests for ModelRouter — route(), explain_routing(), get_routing_stats(), fallback.
"""
import pytest
from unittest.mock import MagicMock
from core.models.capabilities import ModelCapability
from core.models.descriptor import ModelDescriptor
from core.models.registry import ModelRegistry
from core.model_routing.request import ModelRoutingRequest
from core.model_routing.result import ModelRoutingResult
from core.model_routing.policy import SelectionPolicy
from core.model_routing.reliability import ModelPerformanceStore
from core.model_routing.router import ModelRouter


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_desc(
    provider: str = "gemini",
    model_id: str = "gemini-2.0-flash",
    caps: frozenset = frozenset({ModelCapability.GENERAL_CHAT}),
    priority: int = 1,
    enabled: bool = True,
) -> ModelDescriptor:
    return ModelDescriptor(
        model_id     = model_id,
        display_name = model_id,
        provider     = provider,
        capabilities = caps,
        priority     = priority,
        enabled      = enabled,
        context_window = 128_000,
    )


def _make_provider(health: str = "READY") -> MagicMock:
    p = MagicMock()
    p.is_available.return_value = health in ("READY", "CONFIGURED", "DEGRADED")
    p.get_status.return_value   = {"health_state": health}
    return p


def _build_router(
    descriptors: list,
    providers: dict = None,
) -> ModelRouter:
    """Build a test router with given descriptors registered."""
    registry = ModelRegistry()
    for desc in descriptors:
        try:
            registry.register(desc)
        except ValueError:
            pass

    perf_store = ModelPerformanceStore()
    policy     = SelectionPolicy(performance_store=perf_store)

    if providers is None:
        providers = {d.provider: _make_provider("READY") for d in descriptors}

    return ModelRouter(
        registry           = registry,
        policy             = policy,
        perf_store         = perf_store,
        provider_instances = providers,
    )


class TestRouteBasic:
    def test_successful_route_returns_success(self):
        router = _build_router([_make_desc()])
        result = router.route(ModelRoutingRequest())
        assert result.success is True
        assert result.provider == "gemini"
        assert result.model_id == "gemini-2.0-flash"

    def test_failed_route_when_no_models(self):
        registry   = ModelRegistry()
        perf_store = ModelPerformanceStore()
        policy     = SelectionPolicy()
        router = ModelRouter(registry=registry, policy=policy, perf_store=perf_store)
        result = router.route(ModelRoutingRequest())
        assert result.success is False
        assert "No models" in result.reason

    def test_failed_route_when_all_filtered(self):
        router = _build_router([_make_desc(caps=frozenset({ModelCapability.GENERAL_CHAT}))])
        request = ModelRoutingRequest.build(required_capabilities=[ModelCapability.VISION])
        result = router.route(request)
        assert result.success is False
        assert len(result.rejected_candidates) > 0

    def test_result_contains_request_id(self):
        router = _build_router([_make_desc()])
        request = ModelRoutingRequest.build(request_id="my-req-001")
        result = router.route(request)
        assert result.request_id == "my-req-001"

    def test_result_contains_routing_latency(self):
        router = _build_router([_make_desc()])
        result = router.route(ModelRoutingRequest())
        assert result.routing_latency_s >= 0

    def test_route_never_raises(self):
        """route() must never raise even with adversarial registry."""
        registry = MagicMock()
        registry.list_models.side_effect = RuntimeError("registry crashed")
        policy = SelectionPolicy()
        perf = ModelPerformanceStore()
        router = ModelRouter(registry=registry, policy=policy, perf_store=perf)
        result = router.route(ModelRoutingRequest())
        assert result.success is False


class TestFallbackCandidates:
    def test_fallback_list_max_size(self):
        descs = [
            _make_desc(model_id=f"m{i}", priority=i+1)
            for i in range(5)
        ]
        request = ModelRoutingRequest.build(max_fallback_attempts=2)
        router  = _build_router(descs)
        result  = router.route(request)
        assert result.success is True
        assert len(result.fallback_candidates) <= 2

    def test_no_duplicate_fallback_candidates(self):
        descs = [_make_desc(model_id=f"m{i}", priority=i+1) for i in range(4)]
        router = _build_router(descs)
        result = router.route(ModelRoutingRequest())
        seen = set()
        for fc in result.fallback_candidates:
            key = (fc.provider, fc.model_id)
            assert key not in seen, f"Duplicate fallback: {key}"
            seen.add(key)

    def test_primary_not_in_fallback(self):
        descs = [_make_desc(model_id=f"m{i}", priority=i+1) for i in range(3)]
        router = _build_router(descs)
        result = router.route(ModelRoutingRequest())
        primary_key = (result.provider, result.model_id)
        for fc in result.fallback_candidates:
            assert (fc.provider, fc.model_id) != primary_key

    def test_fallback_ranks_are_sequential(self):
        descs = [_make_desc(model_id=f"m{i}", priority=i+1) for i in range(4)]
        request = ModelRoutingRequest.build(max_fallback_attempts=3)
        router  = _build_router(descs)
        result  = router.route(request)
        for i, fc in enumerate(result.fallback_candidates):
            assert fc.rank == i + 1


class TestExecuteRouted:
    def test_primary_success(self):
        router = _build_router([_make_desc()])

        def inference_fn(provider, model_id, prompt):
            return f"OK from {provider}/{model_id}"

        response, result = router.execute_routed(
            ModelRoutingRequest(), inference_fn, "Hello"
        )
        assert "OK from" in response
        assert result.success is True

    def test_primary_failure_tries_fallback(self):
        descs = [
            _make_desc(model_id="primary",  priority=1),
            _make_desc(model_id="fallback", priority=2),
        ]
        router = _build_router(descs)
        call_count = {"n": 0}

        def inference_fn(provider, model_id, prompt):
            call_count["n"] += 1
            if model_id == "primary":
                raise RuntimeError("primary failed")
            return f"fallback response from {model_id}"

        response, result = router.execute_routed(
            ModelRoutingRequest.build(max_fallback_attempts=2),
            inference_fn,
            "Hello",
        )
        assert "fallback" in response.lower()
        assert call_count["n"] >= 2

    def test_all_failures_returns_error_string(self):
        router = _build_router([_make_desc()])

        def inference_fn(provider, model_id, prompt):
            raise RuntimeError("always fails")

        response, result = router.execute_routed(
            ModelRoutingRequest.build(max_fallback_attempts=0),
            inference_fn,
            "test",
        )
        assert "[ROUTER ERROR]" in response

    def test_no_candidate_returns_error_string(self):
        router = _build_router([_make_desc(caps=frozenset({ModelCapability.GENERAL_CHAT}))])
        request = ModelRoutingRequest.build(required_capabilities=[ModelCapability.VISION])

        def inference_fn(p, m, prompt):
            return "should not reach"

        response, result = router.execute_routed(request, inference_fn, "test")
        assert "[ROUTER ERROR]" in response
        assert result.success is False


class TestRoutingStats:
    def test_stats_initialized_to_zero(self):
        router = _build_router([_make_desc()])
        stats = router.get_routing_stats()
        assert stats["total_routing_requests"] == 0
        assert stats["routing_successes"]      == 0

    def test_stats_increment_on_success(self):
        router = _build_router([_make_desc()])
        router.route(ModelRoutingRequest())
        stats = router.get_routing_stats()
        assert stats["total_routing_requests"] == 1
        assert stats["routing_successes"]      == 1
        assert stats["routing_failures"]       == 0

    def test_stats_increment_on_failure(self):
        registry   = ModelRegistry()
        policy     = SelectionPolicy()
        perf_store = ModelPerformanceStore()
        router = ModelRouter(registry=registry, policy=policy, perf_store=perf_store)
        router.route(ModelRoutingRequest())
        stats = router.get_routing_stats()
        assert stats["routing_failures"] == 1

    def test_stats_returns_copy_not_reference(self):
        router = _build_router([_make_desc()])
        stats1 = router.get_routing_stats()
        router.route(ModelRoutingRequest())
        stats2 = router.get_routing_stats()
        assert stats1["total_routing_requests"] == 0
        assert stats2["total_routing_requests"] == 1


class TestExplainRouting:
    def test_explain_returns_string(self):
        router = _build_router([_make_desc()])
        explanation = router.explain_routing(ModelRoutingRequest())
        assert isinstance(explanation, str)
        assert len(explanation) > 50

    def test_explain_contains_selected(self):
        router = _build_router([_make_desc(model_id="gemini-2.0-flash")])
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "SELECTED" in explanation or "gemini-2.0-flash" in explanation

    def test_explain_contains_rejected_section(self):
        router = _build_router([
            _make_desc(model_id="m1"),
            _make_desc(model_id="disabled-m", enabled=False),
        ])
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "Rejected" in explanation or "rejected" in explanation

    def test_explain_no_candidates_handled(self):
        registry   = ModelRegistry()
        policy     = SelectionPolicy()
        perf_store = ModelPerformanceStore()
        router = ModelRouter(registry=registry, policy=policy, perf_store=perf_store)
        explanation = router.explain_routing(ModelRoutingRequest())
        assert "FAILED" in explanation or "No" in explanation
