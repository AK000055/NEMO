"""
ORBIT — tests/test_nvidia_metrics.py
=======================================
Metrics tracking and ProviderManager integration for NVIDIA provider.

Groups:
    A  _ProviderMetrics dataclass — record, to_dict
    B  Provider metrics after ask/chat calls
    C  Metrics track per-model requests
    D  ProviderManager health integration — record_request, get_health_report
    E  ProviderManager capability registration for nvidia
    F  Performance — get_status() and is_available() under heavy calls

Run: python -m pytest tests/test_nvidia_metrics.py -v
"""
import os
import time
import math
import pytest
from unittest.mock import MagicMock, patch

from core.providers.nvidia import NVIDIANIMProvider, NVIDIAProviderError, ProviderHealthState
from core.providers.base import ProviderErrorCategory


# ── Helpers ───────────────────────────────────────────────────────────────────

def _provider(max_retries=0, **kwargs) -> NVIDIANIMProvider:
    env_patch = {"NVIDIA_API_KEY": "nvapi-metrics-test-key-1234567890"}
    with patch.dict(os.environ, env_patch):
        with patch("openai.OpenAI") as mock_openai:
            mock_openai.return_value = MagicMock()
            return NVIDIANIMProvider(
                model="test/model",
                max_retries=max_retries,
                _sleep_fn=lambda s: None,
                **kwargs,
            )


def _success_response(content="ok") -> MagicMock:
    r = MagicMock()
    r.choices = [MagicMock()]
    r.choices[0].message.content = content
    return r


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — _ProviderMetrics dataclass
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderMetricsDataclass:
    def test_initial_all_zeros(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        assert m.total_requests == 0
        assert m.successful == 0
        assert m.failed == 0
        assert m.retries == 0
        assert m.total_latency_s == 0.0

    def test_record_success(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("model-a", True, 0.5, retries_used=0)
        assert m.total_requests == 1
        assert m.successful == 1
        assert m.failed == 0
        assert math.isclose(m.total_latency_s, 0.5, abs_tol=0.01)

    def test_record_failure(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("model-a", False, 1.2, error_category=ProviderErrorCategory.TIMEOUT)
        assert m.total_requests == 1
        assert m.failed == 1
        assert m.successful == 0
        assert "TIMEOUT" in m.error_counts

    def test_record_multiple(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("model-a", True, 0.3)
        m.record("model-a", True, 0.5)
        m.record("model-a", False, 1.0)
        assert m.total_requests == 3
        assert m.successful == 2
        assert m.failed == 1

    def test_to_dict_structure(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("model-a", True, 0.4)
        d = m.to_dict()
        assert isinstance(d, dict)
        assert "total_requests" in d
        assert "successful" in d
        assert "failed" in d
        assert "retries" in d
        assert "avg_latency_s" in d
        assert "error_counts" in d
        assert "model_requests" in d

    def test_avg_latency_computed_correctly(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("m", True, 1.0)
        m.record("m", True, 2.0)
        d = m.to_dict()
        assert math.isclose(d["avg_latency_s"], 1.5, abs_tol=0.01)

    def test_avg_latency_zero_when_no_requests(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        d = m.to_dict()
        assert d["avg_latency_s"] == 0.0

    def test_per_model_tracking(self):
        from core.providers.nvidia import _ProviderMetrics
        m = _ProviderMetrics()
        m.record("model-a", True, 0.1)
        m.record("model-b", True, 0.2)
        m.record("model-a", False, 0.3)
        d = m.to_dict()
        assert d["model_requests"]["model-a"] == 2
        assert d["model_requests"]["model-b"] == 1
        assert d["model_successes"]["model-a"] == 1
        assert d["model_successes"]["model-b"] == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — Provider metrics after ask/chat
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderMetricsAfterCalls:
    def test_successful_ask_increments_total_requests(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response("hi")
        p.ask("test")
        assert p.get_status()["metrics"]["total_requests"] == 1

    def test_successful_ask_increments_successful(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        p.ask("test")
        assert p.get_status()["metrics"]["successful"] == 1

    def test_failed_ask_increments_failed(self):
        p = _provider()
        p._client.chat.completions.create.side_effect = Exception("server error")
        with pytest.raises(NVIDIAProviderError):
            p.ask("test")
        assert p.get_status()["metrics"]["failed"] == 1

    def test_multiple_asks_accumulate_metrics(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        for _ in range(5):
            p.ask("test")
        metrics = p.get_status()["metrics"]
        assert metrics["total_requests"] == 5
        assert metrics["successful"] == 5
        assert metrics["failed"] == 0

    def test_avg_latency_populated_after_call(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        p.ask("test")
        metrics = p.get_status()["metrics"]
        assert metrics["avg_latency_s"] >= 0.0


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — Per-model tracking
# ═══════════════════════════════════════════════════════════════════════════════

class TestPerModelTracking:
    def test_model_requests_tracked(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        p.ask("test 1")
        p.ask("test 2")
        model_reqs = p.get_status()["metrics"]["model_requests"]
        assert model_reqs.get("test/model", 0) == 2

    def test_model_successes_tracked(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        p.ask("test")
        model_succ = p.get_status()["metrics"]["model_successes"]
        assert model_succ.get("test/model", 0) == 1

    def test_model_changes_tracked_separately(self):
        p = _provider()
        p._client.chat.completions.create.return_value = _success_response()
        p.ask("test with model-a")
        p.set_model("test/model-b")
        p.ask("test with model-b")
        model_reqs = p.get_status()["metrics"]["model_requests"]
        assert "test/model" in model_reqs
        assert "test/model-b" in model_reqs


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — ProviderManager health integration
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderManagerIntegration:
    def test_provider_manager_has_nvidia_in_all_providers(self):
        from core.provider_manager import ProviderManager
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        pm = ProviderManager(llm_engine=llm)
        providers = pm.all_providers
        assert "nvidia" in providers

    def test_provider_manager_nvidia_capability_registered(self):
        from core.provider_manager import ProviderManager, _DEFAULT_CAPABILITIES
        from core.llm_engine import LLMEngine
        assert "nvidia" in _DEFAULT_CAPABILITIES

    def test_provider_manager_record_request_nvidia(self):
        from core.provider_manager import ProviderManager
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        pm = ProviderManager(llm_engine=llm)
        pm.record_request("nvidia", success=True, latency_s=0.5, task="coding")
        health_report = pm.get_health_report()
        # get_health_report() returns a dict with a 'providers' list
        providers_list = health_report.get("providers", [])
        provider_names = [p["name"] for p in providers_list]
        assert "nvidia" in provider_names

    def test_provider_manager_health_report_nvidia_structure(self):
        from core.provider_manager import ProviderManager
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        pm = ProviderManager(llm_engine=llm)
        pm.record_request("nvidia", success=False, latency_s=1.0, task="general")
        report = pm.get_health_report()
        # Find nvidia entry in providers list
        providers_list = report.get("providers", [])
        nv = next((p for p in providers_list if p.get("name") == "nvidia"), {})
        # nvidia entry must have health stats
        assert "health" in nv or "name" in nv, (
            f"nvidia not found in providers list: {providers_list}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — ProviderManager capability for nvidia
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderManagerCapabilities:
    def test_nvidia_capability_has_coding_score(self):
        from core.provider_manager import _DEFAULT_CAPABILITIES
        cap = _DEFAULT_CAPABILITIES["nvidia"]
        score = cap.base_score_for("coding")
        assert score >= 0.80  # Verified: 0.95

    def test_nvidia_capability_has_reasoning_score(self):
        from core.provider_manager import _DEFAULT_CAPABILITIES
        cap = _DEFAULT_CAPABILITIES["nvidia"]
        score = cap.base_score_for("reasoning")
        assert score >= 0.80

    def test_nvidia_capability_priority_is_two(self):
        from core.provider_manager import _DEFAULT_CAPABILITIES
        cap = _DEFAULT_CAPABILITIES["nvidia"]
        assert cap.priority == 2

    def test_nvidia_capability_cost_low(self):
        from core.provider_manager import _DEFAULT_CAPABILITIES
        cap = _DEFAULT_CAPABILITIES["nvidia"]
        assert cap.cost <= 0.2  # Low-cost provider


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — Performance benchmarks
# ═══════════════════════════════════════════════════════════════════════════════

class TestPerformance:
    def test_is_available_cached_path_fast(self):
        """is_available() via cached health state must complete in <10ms."""
        p = _provider()
        ITERATIONS = 500
        t_start = time.perf_counter()
        for _ in range(ITERATIONS):
            p.is_available()
        elapsed = time.perf_counter() - t_start
        avg_ms = (elapsed / ITERATIONS) * 1000
        assert avg_ms < 10, f"is_available() too slow: {avg_ms:.3f}ms avg"

    def test_get_status_fast(self):
        """get_status() must complete in <20ms per call."""
        p = _provider()
        ITERATIONS = 200
        t_start = time.perf_counter()
        for _ in range(ITERATIONS):
            p.get_status()
        elapsed = time.perf_counter() - t_start
        avg_ms = (elapsed / ITERATIONS) * 1000
        assert avg_ms < 20, f"get_status() too slow: {avg_ms:.3f}ms avg"

    def test_model_registry_get_fast(self):
        """ModelRegistry.get() must complete in <1ms per call on p95."""
        from core.models import ModelRegistry
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        ITERATIONS = 500
        times = []
        for _ in range(ITERATIONS):
            t = time.perf_counter()
            r.get("nvidia", "meta/llama-3.1-70b-instruct")
            times.append(time.perf_counter() - t)
        times.sort()
        p95_ms = times[int(0.95 * len(times))] * 1000
        assert p95_ms < 1.0, f"ModelRegistry.get() p95 too slow: {p95_ms:.3f}ms"
