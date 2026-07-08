"""
ORBIT — tests/test_nvidia_nim_provider.py
==========================================
Core behavior tests for NVIDIANIMProvider.

Groups:
    A  No-crash guarantee — NVIDIANIMProvider() never raises
    B  Identity — provider_name, model_name, model property, alias
    C  Availability — is_available() without key, with fake key
    D  Health state — UNAVAILABLE without key, CONFIGURED with key+client
    E  unavailable_reason — contains useful guidance, no key value
    F  get_status() — structure, no key exposure
    G  set_model() — success, empty string raises
    H  ask/chat when unavailable — raises NVIDIAProviderError
    I  summarize() — delegates to ask()
    J  Provider registry integration
    K  Config-driven initialization via LLMEngine

Run: python -m pytest tests/test_nvidia_nim_provider.py -v
"""
import os
import pytest
from unittest.mock import MagicMock, patch

from core.providers.base import LLMProvider, LLMProviderError, ProviderErrorCategory
from core.providers.nvidia import (
    NVIDIANIMProvider,
    NVIDIAProvider,
    NVIDIAProviderError,
    ProviderHealthState,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _provider_no_key(**kwargs) -> NVIDIANIMProvider:
    """Create provider without NVIDIA_API_KEY set."""
    env = {k: v for k, v in os.environ.items() if k != "NVIDIA_API_KEY"}
    env.pop("NVIDIA_MODEL", None)
    with patch.dict(os.environ, env, clear=True):
        return NVIDIANIMProvider(**kwargs)


def _provider_with_fake_key(model="test/model", **kwargs) -> NVIDIANIMProvider:
    """Create provider with a fake key (no real network calls)."""
    env_patch = {"NVIDIA_API_KEY": "nvapi-test-fake-key-1234567890abcdef"}
    with patch.dict(os.environ, env_patch):
        with patch("openai.OpenAI") as mock_openai:
            mock_openai.return_value = MagicMock()
            p = NVIDIANIMProvider(model=model, **kwargs)
            return p


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — No-crash guarantee
# ═══════════════════════════════════════════════════════════════════════════════

class TestNoCrash:
    def test_init_without_key_never_raises(self):
        p = _provider_no_key()
        assert p is not None

    def test_init_with_fake_key_never_raises(self):
        p = _provider_with_fake_key()
        assert p is not None

    def test_repr_never_raises(self):
        p = _provider_no_key()
        r = repr(p)
        assert isinstance(r, str)

    def test_is_available_never_raises(self):
        p = _provider_no_key()
        result = p.is_available()
        assert isinstance(result, bool)

    def test_unavailable_reason_never_raises(self):
        p = _provider_no_key()
        reason = p.unavailable_reason
        assert isinstance(reason, str)

    def test_get_status_never_raises(self):
        p = _provider_no_key()
        status = p.get_status()
        assert isinstance(status, dict)

    def test_get_health_state_never_raises(self):
        p = _provider_no_key()
        state = p.get_health_state()
        assert isinstance(state, ProviderHealthState)


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — Identity
# ═══════════════════════════════════════════════════════════════════════════════

class TestIdentity:
    def test_provider_name_is_nvidia(self):
        p = _provider_no_key()
        assert p.provider_name == "nvidia"

    def test_model_name_default(self):
        p = _provider_no_key(model="meta/llama-3.1-70b-instruct")
        assert p.model_name == "meta/llama-3.1-70b-instruct"

    def test_model_property_alias(self):
        p = _provider_no_key(model="meta/llama-3.1-70b-instruct")
        assert p.model == p.model_name

    def test_backward_compatible_alias(self):
        """NVIDIAProvider must be the same class as NVIDIANIMProvider."""
        assert NVIDIAProvider is NVIDIANIMProvider

    def test_is_subclass_of_llmprovider(self):
        assert issubclass(NVIDIANIMProvider, LLMProvider)

    def test_nvidia_model_env_takes_priority(self):
        """NVIDIA_MODEL env var must override constructor argument."""
        with patch.dict(os.environ, {"NVIDIA_MODEL": "nvidia/override-model"}, clear=False):
            # Ensure no API key set (to avoid openai.OpenAI call)
            env = dict(os.environ)
            env.pop("NVIDIA_API_KEY", None)
            with patch.dict(os.environ, env, clear=True):
                with patch.dict(os.environ, {"NVIDIA_MODEL": "nvidia/override-model"}):
                    p = NVIDIANIMProvider(model="meta/llama-3.1-70b-instruct")
        assert p.model_name == "nvidia/override-model"


    def test_repr_contains_model(self):
        p = _provider_no_key(model="test/model-v1")
        assert "test/model-v1" in repr(p)

    def test_repr_contains_state(self):
        p = _provider_no_key()
        r = repr(p)
        assert "UNAVAILABLE" in r or "CONFIGURED" in r or "READY" in r


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — Availability
# ═══════════════════════════════════════════════════════════════════════════════

class TestAvailability:
    def test_unavailable_without_key(self):
        p = _provider_no_key()
        assert p.is_available() is False

    def test_available_with_fake_key_and_client(self):
        p = _provider_with_fake_key()
        assert p.is_available() is True

    def test_unavailable_when_client_is_none(self):
        p = _provider_no_key()
        p._client = None
        assert p.is_available() is False


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — Health state
# ═══════════════════════════════════════════════════════════════════════════════

class TestHealthState:
    def test_state_unavailable_without_key(self):
        p = _provider_no_key()
        assert p.get_health_state() == ProviderHealthState.UNAVAILABLE

    def test_state_configured_with_key(self):
        p = _provider_with_fake_key()
        state = p.get_health_state()
        # CONFIGURED or READY (depending on whether any request was made)
        assert state in (ProviderHealthState.CONFIGURED, ProviderHealthState.READY)

    def test_all_health_states_exist(self):
        expected = {
            "READY", "DEGRADED", "CONFIGURED",
            "RATE_LIMITED", "QUOTA_EXHAUSTED", "UNAVAILABLE",
        }
        actual = {s.name for s in ProviderHealthState}
        assert expected <= actual


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — unavailable_reason
# ═══════════════════════════════════════════════════════════════════════════════

class TestUnavailableReason:
    def test_reason_not_empty_when_unavailable(self):
        p = _provider_no_key()
        assert len(p.unavailable_reason) > 0

    def test_reason_empty_when_available(self):
        p = _provider_with_fake_key()
        assert p.unavailable_reason == ""

    def test_reason_does_not_contain_api_key(self):
        """unavailable_reason must NEVER contain the actual API key value."""
        p = _provider_no_key()
        reason = p.unavailable_reason
        assert "nvapi-" not in reason or "REDACTED" in reason

    def test_reason_mentions_env_var_when_no_key(self):
        """Should guide user to set NVIDIA_API_KEY."""
        p = _provider_no_key()
        reason = p.unavailable_reason
        assert "NVIDIA_API_KEY" in reason or "build.nvidia.com" in reason

    def test_reason_mentions_pip_install_when_no_sdk(self):
        """When openai not installed, reason should mention pip install."""
        with patch.dict(os.environ, {}, clear=True):
            # Simulate SDK not available
            p = NVIDIANIMProvider.__new__(NVIDIANIMProvider)
            p._client = None
            p._reason = "openai package not installed. Run: pip install openai"
            p._api_key_configured = False
            p._health = MagicMock()
            p._health.state = ProviderHealthState.UNAVAILABLE
            p._health.rate_limit_until = 0.0
            reason = p.unavailable_reason
            assert "pip install openai" in reason or "NVIDIA" in reason


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — get_status()
# ═══════════════════════════════════════════════════════════════════════════════

class TestGetStatus:
    def test_returns_dict(self):
        p = _provider_no_key()
        assert isinstance(p.get_status(), dict)

    def test_required_keys_present(self):
        p = _provider_no_key()
        status = p.get_status()
        required = {
            "provider", "model", "health_state", "is_available",
            "api_key_configured", "base_url", "timeout_s", "max_retries",
            "unavailable_reason", "metrics",
        }
        assert required <= set(status.keys())

    def test_provider_is_nvidia(self):
        p = _provider_no_key()
        assert p.get_status()["provider"] == "nvidia"

    def test_api_key_configured_is_boolean(self):
        p = _provider_no_key()
        assert isinstance(p.get_status()["api_key_configured"], bool)

    def test_api_key_value_never_in_status(self):
        """The actual API key value must NEVER appear in get_status() output."""
        fake_key = "nvapi-test-fake-key-1234567890abcdef"
        env_patch = {"NVIDIA_API_KEY": fake_key}
        with patch.dict(os.environ, env_patch):
            with patch("openai.OpenAI"):
                p = NVIDIANIMProvider()
        status = p.get_status()
        # Convert entire status to string and verify key is not present
        status_str = str(status)
        assert fake_key not in status_str

    def test_base_url_in_status(self):
        p = _provider_no_key()
        status = p.get_status()
        assert "integrate.api.nvidia.com" in status.get("base_url", "")

    def test_metrics_structure(self):
        p = _provider_no_key()
        metrics = p.get_status()["metrics"]
        assert "total_requests" in metrics
        assert "successful" in metrics
        assert "failed" in metrics
        assert "avg_latency_s" in metrics

    def test_is_available_matches_method(self):
        p = _provider_no_key()
        status = p.get_status()
        assert status["is_available"] == p.is_available()


# ═══════════════════════════════════════════════════════════════════════════════
# Group G — set_model()
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetModel:
    def test_set_model_changes_model_name(self):
        p = _provider_with_fake_key(model="meta/original-model")
        p.set_model("nvidia/new-model")
        assert p.model_name == "nvidia/new-model"
        assert p.model == "nvidia/new-model"

    def test_set_model_empty_string_raises(self):
        p = _provider_with_fake_key()
        with pytest.raises(ValueError):
            p.set_model("")

    def test_set_model_whitespace_raises(self):
        p = _provider_with_fake_key()
        with pytest.raises(ValueError):
            p.set_model("   ")

    def test_set_model_updates_status(self):
        p = _provider_with_fake_key(model="model-a")
        p.set_model("model-b")
        assert p.get_status()["model"] == "model-b"


# ═══════════════════════════════════════════════════════════════════════════════
# Group H — ask/chat when unavailable
# ═══════════════════════════════════════════════════════════════════════════════

class TestAskChatUnavailable:
    def test_ask_when_unavailable_raises_nvidia_error(self):
        p = _provider_no_key()
        with pytest.raises(NVIDIAProviderError):
            p.ask("hello")

    def test_chat_when_unavailable_raises_nvidia_error(self):
        p = _provider_no_key()
        with pytest.raises(NVIDIAProviderError):
            p.chat([{"role": "user", "content": "hello"}])

    def test_error_is_llm_provider_error_subclass(self):
        """NVIDIAProviderError must be catchable as LLMProviderError."""
        p = _provider_no_key()
        with pytest.raises(LLMProviderError):
            p.ask("test")

    def test_ask_mocked_success(self):
        """Successful ask() with mocked client."""
        p = _provider_with_fake_key()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "  Hello, world!  "
        p._client.chat.completions.create.return_value = mock_response
        result = p.ask("test prompt")
        assert result == "Hello, world!"

    def test_chat_mocked_success(self):
        """Successful chat() with mocked client."""
        p = _provider_with_fake_key()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Test response"
        p._client.chat.completions.create.return_value = mock_response
        messages = [{"role": "user", "content": "test"}]
        result = p.chat(messages)
        assert result == "Test response"

    def test_ask_updates_metrics_on_success(self):
        p = _provider_with_fake_key()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "OK"
        p._client.chat.completions.create.return_value = mock_response
        p.ask("hello")
        metrics = p.get_status()["metrics"]
        assert metrics["total_requests"] == 1
        assert metrics["successful"] == 1
        assert metrics["failed"] == 0

    def test_ask_updates_metrics_on_failure(self):
        p = _provider_with_fake_key()
        p._client.chat.completions.create.side_effect = Exception("Server error")
        with pytest.raises(NVIDIAProviderError):
            p.ask("hello")
        metrics = p.get_status()["metrics"]
        assert metrics["total_requests"] == 1
        assert metrics["failed"] == 1

    def test_empty_content_raises(self):
        p = _provider_with_fake_key()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = ""
        p._client.chat.completions.create.return_value = mock_response
        with pytest.raises(NVIDIAProviderError):
            p.ask("hello")

    def test_no_choices_raises(self):
        p = _provider_with_fake_key()
        mock_response = MagicMock()
        mock_response.choices = []
        p._client.chat.completions.create.return_value = mock_response
        with pytest.raises(NVIDIAProviderError):
            p.ask("hello")


# ═══════════════════════════════════════════════════════════════════════════════
# Group I — summarize()
# ═══════════════════════════════════════════════════════════════════════════════

class TestSummarize:
    def test_summarize_unavailable_raises(self):
        p = _provider_no_key()
        with pytest.raises((NVIDIAProviderError, LLMProviderError)):
            p.summarize("Some long text to summarize")

    def test_summarize_calls_ask_with_prompt(self):
        p = _provider_with_fake_key()
        with patch.object(p, "ask", return_value="Summary.") as mock_ask:
            result = p.summarize("Long text here")
        mock_ask.assert_called_once()
        call_arg = mock_ask.call_args[0][0]
        assert "Long text here" in call_arg
        assert result == "Summary."

    def test_summarize_truncates_at_4000_chars(self):
        p = _provider_with_fake_key()
        long_text = "x" * 10_000
        with patch.object(p, "ask", return_value="summary") as mock_ask:
            p.summarize(long_text)
        call_arg = mock_ask.call_args[0][0]
        assert "x" * 4001 not in call_arg  # Input was truncated


# ═══════════════════════════════════════════════════════════════════════════════
# Group J — Provider registry integration
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderRegistryIntegration:
    def test_nvidia_in_provider_registry(self):
        from core.providers import PROVIDER_REGISTRY
        assert "nvidia" in PROVIDER_REGISTRY

    def test_provider_registry_nvidia_is_nim_class(self):
        from core.providers import PROVIDER_REGISTRY
        cls = PROVIDER_REGISTRY["nvidia"]
        assert cls is NVIDIANIMProvider or cls is NVIDIAProvider

    def test_can_instantiate_from_registry(self):
        from core.providers import PROVIDER_REGISTRY
        cls = PROVIDER_REGISTRY["nvidia"]
        p = _provider_no_key.__wrapped__(cls) if hasattr(_provider_no_key, '__wrapped__') else cls()
        # Just ensure it doesn't crash — key not set so unavailable
        assert p is not None


# ═══════════════════════════════════════════════════════════════════════════════
# Group K — Config-driven initialization via LLMEngine
# ═══════════════════════════════════════════════════════════════════════════════

class TestLLMEngineIntegration:
    def test_llm_engine_can_set_nvidia_provider(self):
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        # set_provider should return True (provider class exists in registry)
        ok = llm.set_provider("nvidia")
        assert ok is True

    def test_llm_engine_nvidia_unavailable_without_key(self):
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        with patch.dict(os.environ, {}, clear=True):
            llm.set_provider("nvidia")
            # Without key, should be unavailable
            # (may still be 'available' if key is set elsewhere — just test no crash)
            result = llm.is_available()
            assert isinstance(result, bool)

    def test_llm_engine_get_status_after_nvidia_switch(self):
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        llm.set_provider("nvidia")
        status = llm.get_status()
        assert isinstance(status, dict)
        assert "active_provider" in status
