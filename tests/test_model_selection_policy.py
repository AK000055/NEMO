"""
tests/test_model_selection_policy.py
=====================================
Tests for SelectionPolicy — hard filters, scoring, tie-breaking.
"""
import pytest
from unittest.mock import MagicMock
from core.models.capabilities import ModelCapability
from core.models.descriptor import ModelDescriptor
from core.model_routing.request import ModelRoutingRequest
from core.model_routing.eligibility import EligibilityStatus
from core.model_routing.policy import SelectionPolicy, DEFAULT_WEIGHTS
from core.model_routing.reliability import ModelPerformanceStore


# ── Helpers ──────────────────────────────────────────────────────────────────

def _desc(
    provider:    str = "gemini",
    model_id:    str = "gemini-2.0-flash",
    caps:        frozenset = frozenset({ModelCapability.GENERAL_CHAT}),
    priority:    int   = 1,
    enabled:     bool  = True,
    experimental: bool = False,
    context_window: int = 128_000,
    supports_tools: bool = False,
    supports_structured_output: bool = False,
    modalities_in: frozenset = frozenset({"text"}),
) -> ModelDescriptor:
    return ModelDescriptor(
        model_id    = model_id,
        display_name = model_id,
        provider    = provider,
        capabilities = caps,
        priority    = priority,
        enabled     = enabled,
        experimental = experimental,
        context_window = context_window,
        supports_tools = supports_tools,
        supports_structured_output = supports_structured_output,
        modalities_in = modalities_in,
    )


def _eligible_providers(names=("gemini",)) -> dict:
    """Build provider_instances dict with all providers returning READY."""
    result = {}
    for name in names:
        p = MagicMock()
        p.is_available.return_value = True
        p.get_status.return_value   = {"health_state": "READY"}
        result[name] = p
    return result


class TestDefaultWeights:
    def test_all_weight_keys_present(self):
        for key in ("capability", "provider_health", "priority", "preference",
                    "reliability", "latency", "cost"):
            assert key in DEFAULT_WEIGHTS

    def test_all_weights_positive(self):
        for k, v in DEFAULT_WEIGHTS.items():
            assert v >= 0, f"Weight {k}={v} is negative"


class TestHardFiltersEnabled:
    def setup_method(self):
        self.policy = SelectionPolicy()

    def test_disabled_model_rejected(self):
        candidates = [_desc(enabled=False)]
        request = ModelRoutingRequest()
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert len(rejected) == 1
        assert "disabled" in rejected[0].rejection_reason.lower()

    def test_experimental_model_rejected_by_default(self):
        candidates = [_desc(experimental=True)]
        request = ModelRoutingRequest()  # allow_experimental=False by default
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "experimental" in rejected[0].rejection_reason.lower()

    def test_experimental_model_allowed_when_flag_set(self):
        candidates = [_desc(experimental=True)]
        request = ModelRoutingRequest.build(allow_experimental=True)
        passed, _ = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 1

    def test_unavailable_provider_rejected(self):
        candidates = [_desc(provider="nvidia")]
        request = ModelRoutingRequest()
        providers = {"nvidia": MagicMock()}
        providers["nvidia"].is_available.return_value = False
        providers["nvidia"].get_status.return_value   = {"health_state": "UNAVAILABLE"}
        passed, rejected = self.policy.rank(candidates, request, providers)
        assert len(passed) == 0
        assert len(rejected) == 1

    def test_excluded_provider_rejected(self):
        candidates = [_desc(provider="nvidia")]
        request = ModelRoutingRequest.build(excluded_providers=["nvidia"])
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers(["nvidia"]))
        assert len(passed) == 0
        assert "excluded_providers" in rejected[0].rejection_reason.lower()

    def test_excluded_model_rejected(self):
        candidates = [_desc(model_id="model-x")]
        request = ModelRoutingRequest.build(excluded_models=["model-x"])
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "excluded_models" in rejected[0].rejection_reason.lower()

    def test_missing_required_capability_rejected(self):
        candidates = [_desc(caps=frozenset({ModelCapability.GENERAL_CHAT}))]
        request = ModelRoutingRequest.build(required_capabilities=[ModelCapability.CODING])
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "CODING" in rejected[0].rejection_reason

    def test_excluded_capability_present_rejected(self):
        candidates = [_desc(caps=frozenset({ModelCapability.GENERAL_CHAT, ModelCapability.VISION}))]
        request = ModelRoutingRequest.build(excluded_capabilities=[ModelCapability.VISION])
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0

    def test_missing_modality_rejected(self):
        candidates = [_desc(modalities_in=frozenset({"text"}))]
        request = ModelRoutingRequest.build(required_modalities=["image"])
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "modalities" in rejected[0].rejection_reason.lower()

    def test_requires_tools_rejected_when_not_supported(self):
        candidates = [_desc(supports_tools=False)]
        request = ModelRoutingRequest.build(requires_tools=True)
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "tool" in rejected[0].rejection_reason.lower()

    def test_requires_structured_output_rejected_when_not_supported(self):
        candidates = [_desc(supports_structured_output=False)]
        request = ModelRoutingRequest.build(requires_structured_output=True)
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0

    def test_context_window_below_minimum_rejected(self):
        candidates = [_desc(context_window=32_000)]
        request = ModelRoutingRequest.build(minimum_context_window=64_000)
        passed, rejected = self.policy.rank(candidates, request, _eligible_providers())
        assert len(passed) == 0
        assert "Context window" in rejected[0].rejection_reason

    def test_offline_required_rejects_cloud_providers(self):
        candidates = [
            _desc(provider="gemini"),
            _desc(provider="nvidia", model_id="m2"),
        ]
        request = ModelRoutingRequest.build(offline_required=True)
        providers = _eligible_providers(["gemini", "nvidia"])
        passed, rejected = self.policy.rank(candidates, request, providers)
        assert len(passed) == 0  # no offline providers in this list
        assert len(rejected) == 2


class TestScoring:
    def setup_method(self):
        self.policy = SelectionPolicy()

    def test_higher_priority_scores_better(self):
        p1 = _desc(model_id="m1", priority=1)
        p5 = _desc(model_id="m5", priority=5)
        request = ModelRoutingRequest()
        providers = _eligible_providers()
        passed, _ = self.policy.rank([p1, p5], request, providers)
        # m1 (priority=1) should rank first
        assert passed[0].descriptor.model_id == "m1"

    def test_preferred_provider_gets_bonus(self):
        g = _desc(provider="gemini", model_id="gm", priority=2)
        n = _desc(provider="nvidia",  model_id="nm", priority=2)
        request = ModelRoutingRequest.build(preferred_providers=["nvidia"])
        providers = _eligible_providers(["gemini", "nvidia"])
        passed, _ = self.policy.rank([g, n], request, providers)
        assert passed[0].descriptor.provider == "nvidia"

    def test_preferred_model_gets_bonus(self):
        m1 = _desc(model_id="preferred-model", priority=2)
        m2 = _desc(model_id="regular-model",   priority=2)
        request = ModelRoutingRequest.build(preferred_models=["preferred-model"])
        providers = _eligible_providers()
        passed, _ = self.policy.rank([m1, m2], request, providers)
        assert passed[0].descriptor.model_id == "preferred-model"

    def test_scores_are_non_negative(self):
        candidates = [_desc() for _ in range(5)]
        request = ModelRoutingRequest()
        providers = _eligible_providers()
        passed, _ = self.policy.rank(candidates, request, providers)
        for sc in passed:
            assert sc.final_score >= 0.0

    def test_degraded_provider_gets_penalty(self):
        p = MagicMock()
        p.is_available.return_value = True
        p.get_status.return_value   = {"health_state": "DEGRADED"}
        good_provider = MagicMock()
        good_provider.is_available.return_value = True
        good_provider.get_status.return_value   = {"health_state": "READY"}

        degraded_desc = _desc(provider="nvidia", model_id="degraded-m", priority=1)
        healthy_desc  = _desc(provider="gemini", model_id="healthy-m",  priority=1)

        request = ModelRoutingRequest()
        providers = {"nvidia": p, "gemini": good_provider}
        passed, _ = self.policy.rank([degraded_desc, healthy_desc], request, providers)
        # Degraded model gets penalty — healthy should rank higher
        healthy_sc  = next(sc for sc in passed if sc.descriptor.model_id == "healthy-m")
        degraded_sc = next(sc for sc in passed if sc.descriptor.model_id == "degraded-m")
        assert degraded_sc.degradation_penalty > 0
        assert healthy_sc.final_score >= degraded_sc.final_score


class TestTieBreaking:
    def setup_method(self):
        self.policy = SelectionPolicy()

    def test_tie_broken_by_experimental_flag(self):
        stable = _desc(model_id="stable",     experimental=False, priority=1)
        experi = _desc(model_id="experiment", experimental=True,  priority=1)
        request = ModelRoutingRequest.build(allow_experimental=True)
        providers = _eligible_providers()
        passed, _ = self.policy.rank([experi, stable], request, providers)
        # Stable should rank above experimental
        assert passed[0].descriptor.model_id == "stable"

    def test_tie_broken_by_priority(self):
        hi = _desc(model_id="m-hi", priority=1)
        lo = _desc(model_id="m-lo", priority=3)
        request = ModelRoutingRequest()
        providers = _eligible_providers()
        passed, _ = self.policy.rank([lo, hi], request, providers)
        assert passed[0].descriptor.model_id == "m-hi"

    def test_tie_broken_by_model_id_lexical(self):
        a_desc = _desc(model_id="a-model", priority=2)
        z_desc = _desc(model_id="z-model", priority=2)
        request = ModelRoutingRequest()
        providers = _eligible_providers()
        passed, _ = self.policy.rank([z_desc, a_desc], request, providers)
        assert passed[0].descriptor.model_id == "a-model"


class TestPolicyWeights:
    def test_custom_weights_applied(self):
        policy = SelectionPolicy(weights={"capability": 0.0, "priority": 0.0})
        assert policy._weights["capability"] == 0.0
        assert policy._weights["priority"]   == 0.0

    def test_unknown_weight_key_ignored(self):
        policy = SelectionPolicy(weights={"nonexistent_key": 999.0})
        assert "nonexistent_key" not in policy._weights

    def test_policy_name(self):
        policy = SelectionPolicy(name="custom-policy")
        assert policy.name == "custom-policy"
