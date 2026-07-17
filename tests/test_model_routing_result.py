"""
tests/test_model_routing_result.py
=====================================
Tests for ModelRoutingResult, FallbackCandidate, RejectedCandidate.
"""
import json
import pytest
from core.model_routing.result import (
    ModelRoutingResult,
    FallbackCandidate,
    RejectedCandidate,
    _sanitize_reason,
)


class TestSanitizeReason:
    def test_redacts_nvidia_api_key(self):
        msg = "auth error: nvapi-ABCDEFGHIJKLMNabcdef"
        assert "REDACTED" in _sanitize_reason(msg)
        assert "nvapi-ABCDEF" not in _sanitize_reason(msg)

    def test_redacts_openai_key(self):
        msg = "invalid key sk-abcdefghijklmnopqrstuvwxyz12345"
        assert "REDACTED" in _sanitize_reason(msg)
        assert "sk-abcdefghijklmn" not in _sanitize_reason(msg)

    def test_redacts_bearer_token(self):
        msg = "Authorization: Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.test"
        result = _sanitize_reason(msg)
        assert "REDACTED" in result

    def test_safe_reason_unchanged(self):
        msg = "Model is disabled"
        assert _sanitize_reason(msg) == msg

    def test_empty_reason_unchanged(self):
        assert _sanitize_reason("") == ""


class TestFallbackCandidate:
    def test_to_dict_structure(self):
        fc = FallbackCandidate(provider="nvidia", model_id="meta/llama-3.1-70b-instruct",
                               score=0.87, rank=1)
        d = fc.to_dict()
        assert d["rank"]     == 1
        assert d["provider"] == "nvidia"
        assert d["model_id"] == "meta/llama-3.1-70b-instruct"
        assert d["score"]    == 0.87

    def test_frozen(self):
        fc = FallbackCandidate(provider="gemini", model_id="x", score=0.9, rank=1)
        with pytest.raises((AttributeError, TypeError)):
            fc.rank = 2  # type: ignore[misc]


class TestRejectedCandidate:
    def test_to_dict_sanitizes_reason(self):
        rc = RejectedCandidate(
            provider="nvidia",
            model_id="x",
            rejection_reason="auth failed with nvapi-ABCDEFGHIJ123456",
        )
        d = rc.to_dict()
        assert "REDACTED" in d["rejection_reason"]
        assert "nvapi-ABCDEFGHIJ" not in d["rejection_reason"]

    def test_to_dict_normal_reason_intact(self):
        rc = RejectedCandidate(provider="gemini", model_id="y", rejection_reason="Model is disabled")
        d = rc.to_dict()
        assert d["rejection_reason"] == "Model is disabled"


class TestModelRoutingResultSuccess:
    def _make_success(self) -> ModelRoutingResult:
        from core.models.descriptor import ModelDescriptor
        from core.models.capabilities import ModelCapability
        desc = ModelDescriptor(
            model_id="gemini-2.0-flash",
            display_name="Gemini Flash",
            provider="gemini",
            capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
        )
        return ModelRoutingResult(
            success     = True,
            provider    = "gemini",
            model_id    = "gemini-2.0-flash",
            descriptor  = desc,
            score       = 0.92,
            reason      = "Best available model",
            request_id  = "test-001",
            policy_name = "default",
            routing_latency_s = 0.001,
        )

    def test_success_is_true(self):
        res = self._make_success()
        assert res.success is True

    def test_provider_and_model_set(self):
        res = self._make_success()
        assert res.provider == "gemini"
        assert res.model_id == "gemini-2.0-flash"

    def test_to_dict_json_serializable(self):
        res = self._make_success()
        d = res.to_dict()
        json.dumps(d)  # must not raise

    def test_to_dict_has_required_keys(self):
        res = self._make_success()
        d = res.to_dict()
        for key in ("success", "provider", "model_id", "score", "reason",
                    "policy_name", "routing_latency_ms", "request_id"):
            assert key in d

    def test_repr_contains_provider(self):
        res = self._make_success()
        assert "gemini" in repr(res)
        assert "SUCCESS" in repr(res)


class TestModelRoutingResultFailure:
    def test_failure_factory(self):
        res = ModelRoutingResult.failure(
            reason      = "No candidates found",
            request_id  = "req-x",
            policy_name = "default",
        )
        assert res.success is False
        assert res.provider is None
        assert res.model_id is None
        assert res.score    == 0.0

    def test_failure_sanitizes_reason(self):
        res = ModelRoutingResult.failure(reason="Error: nvapi-ABCDEFGHIJabcde")
        assert "REDACTED" in res.reason

    def test_failure_repr_contains_failure(self):
        res = ModelRoutingResult.failure(reason="No models")
        assert "FAILURE" in repr(res)

    def test_failure_json_serializable(self):
        res = ModelRoutingResult.failure(reason="No models", request_id="x")
        json.dumps(res.to_dict())

    def test_failure_with_rejected_candidates(self):
        rejected = (
            RejectedCandidate("nvidia", "m1", "Model is disabled"),
            RejectedCandidate("gemini", "m2", "Provider unavailable"),
        )
        res = ModelRoutingResult.failure(
            reason="All models rejected",
            rejected_candidates=rejected,
        )
        assert len(res.rejected_candidates) == 2

    def test_fallback_candidates_empty_on_failure(self):
        res = ModelRoutingResult.failure(reason="x")
        assert res.fallback_candidates == ()
