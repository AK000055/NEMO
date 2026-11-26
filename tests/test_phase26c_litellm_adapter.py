"""
ORBIT — tests/test_phase26c_litellm_adapter.py
==============================================
Test suite for Phase 26C: LiteLLM Adapter Proof of Concept.

All tests operate with test doubles / mocks — no real credentials or network required.
Covers:
  A. Adapter unit tests (mocked LiteLLM)
  B. Pilot provider tests (OpenAI cloud + Ollama local)
  C. Concurrency and thread-safety tests (Option A worker)
  D. ProviderManager compatibility, scoring, and fallback
  E. Streaming response tests
"""
import concurrent.futures
import threading
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from core.providers.base import LLMProviderError, ProviderErrorCategory
from core.providers.litellm_adapter import (
    LiteLLMAdapter,
    _DedicatedWorker,
    _sanitize_message,
)
from core.provider_manager import ProviderCapability, ProviderHealth, ProviderManager


# ── Test Doubles & Helpers ───────────────────────────────────────────────────

class MockMessage:
    def __init__(self, content: str = "Test response content"):
        self.content = content


class MockDelta:
    def __init__(self, content: str = ""):
        self.content = content


class MockChoice:
    def __init__(self, content: str = "Test response content", finish_reason: str = "stop"):
        self.message = MockMessage(content=content)
        self.finish_reason = finish_reason


class MockStreamChoice:
    def __init__(self, content: str = ""):
        self.delta = MockDelta(content=content)


class MockUsage:
    def __init__(self, prompt_tokens: int = 12, completion_tokens: int = 24, total_tokens: int = 36):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class MockResponse:
    def __init__(
        self,
        content: str = "Test response content",
        model: str = "gpt-4o-mini",
        response_id: str = "chatcmpl-test-123",
        prompt_tokens: int = 12,
        completion_tokens: int = 24,
    ):
        self.choices = [MockChoice(content=content)]
        self.usage = MockUsage(prompt_tokens, completion_tokens, prompt_tokens + completion_tokens)
        self.model = model
        self.id = response_id


class MockStreamChunk:
    def __init__(self, content: str = ""):
        self.choices = [MockStreamChoice(content=content)]


def make_mock_litellm(default_content: str = "Test response content", model: str = "gpt-4o-mini"):
    mock = MagicMock()
    mock.completion.return_value = MockResponse(content=default_content, model=model)
    return mock


# ══════════════════════════════════════════════════════════════════════════════
# Category A: Adapter Unit Tests (Mocked LiteLLM)
# ══════════════════════════════════════════════════════════════════════════════

def test_request_conversion_preserves_messages():
    mock_client = make_mock_litellm()
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    input_messages = [
        {"role": "system", "content": "You are a desktop assistant."},
        {"role": "user", "content": "Open calculator."},
        {"role": "assistant", "content": "Calculator opened."},
        {"role": "user", "content": "Now close it."},
    ]

    response = adapter.chat(input_messages)
    assert response == "Test response content"
    assert mock_client.completion.called

    call_kwargs = mock_client.completion.call_args[1]
    assert call_kwargs["messages"] == input_messages
    adapter.shutdown()


def test_response_conversion_preserves_model_identity():
    mock_client = MagicMock()
    mock_client.completion.return_value = MockResponse(
        content="Success",
        model="gpt-4o-mini-2024-07-18",
        response_id="cmpl-unique-999",
    )
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    res = adapter.ask("Ping")
    assert res == "Success"

    meta = adapter.get_last_response_metadata()
    assert meta["model"] == "gpt-4o-mini-2024-07-18"
    assert meta["id"] == "cmpl-unique-999"
    assert meta["backend"] == "openai"
    assert meta["finish_reason"] == "stop"
    adapter.shutdown()


def test_timeout_propagated_to_litellm_call():
    mock_client = make_mock_litellm()
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", timeout=45.5, litellm_client=mock_client)

    adapter.ask("Hello")
    call_kwargs = mock_client.completion.call_args[1]
    assert call_kwargs["timeout"] == 45.5
    adapter.shutdown()


def test_auth_error_maps_to_nemo_auth_exception():
    mock_client = MagicMock()
    mock_client.completion.side_effect = Exception("HTTP 401 Unauthorized: Invalid API key provided")
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-bad-key", litellm_client=mock_client)

    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("Test auth failure")

    assert exc_info.value.category == ProviderErrorCategory.AUTHENTICATION_ERROR
    assert exc_info.value.http_status == 401
    adapter.shutdown()


def test_rate_limit_maps_to_nemo_rate_limit_exception():
    mock_client = MagicMock()
    mock_client.completion.side_effect = Exception("HTTP 429: RateLimitError: Requests per minute exceeded")
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("Test rate limit")

    assert exc_info.value.category == ProviderErrorCategory.RATE_LIMITED
    assert exc_info.value.http_status == 429
    assert exc_info.value.retryable is True
    adapter.shutdown()


def test_timeout_error_maps_to_nemo_timeout_exception():
    mock_client = MagicMock()
    mock_client.completion.side_effect = TimeoutError("Request timed out after 30 seconds")
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("Test timeout")

    assert exc_info.value.category == ProviderErrorCategory.TIMEOUT
    assert exc_info.value.retryable is True
    adapter.shutdown()


def test_network_error_maps_to_nemo_connectivity_exception():
    mock_client = MagicMock()
    mock_client.completion.side_effect = ConnectionRefusedError("Failed to establish a new connection to host")
    adapter = LiteLLMAdapter(backend="ollama", api_base="http://localhost:11434", litellm_client=mock_client)

    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("Test network connection failure")

    assert exc_info.value.category == ProviderErrorCategory.NETWORK_ERROR
    assert exc_info.value.retryable is True
    adapter.shutdown()


def test_api_key_not_logged_on_error():
    mock_client = MagicMock()
    secret_key = "sk-live-secret-9999888877776666"
    mock_client.completion.side_effect = Exception(f"Failed with key={secret_key} and Bearer {secret_key}")
    adapter = LiteLLMAdapter(backend="openai", api_key=secret_key, litellm_client=mock_client)

    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("Test secret leakage")

    err_str = str(exc_info.value)
    assert secret_key not in err_str
    assert "[REDACTED_CREDENTIAL]" in err_str or "[REDACTED]" in err_str
    adapter.shutdown()


def test_missing_litellm_import_handled_gracefully():
    with patch("core.providers.litellm_adapter._LITELLM_AVAILABLE", False):
        adapter = LiteLLMAdapter(backend="openai", litellm_client=None)
        assert adapter.is_available() is False
        assert "not installed" in adapter.unavailable_reason.lower()

        with pytest.raises(LLMProviderError) as exc_info:
            adapter.ask("Will fail due to missing SDK")

        assert exc_info.value.category == ProviderErrorCategory.SDK_UNAVAILABLE
        adapter.shutdown()


def test_token_usage_preserved_in_response():
    mock_client = MagicMock()
    mock_client.completion.return_value = MockResponse(
        content="Tokens counted",
        prompt_tokens=42,
        completion_tokens=58,
    )
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    res = adapter.ask("Count tokens")
    assert res == "Tokens counted"

    usage = adapter.get_last_token_usage()
    assert usage["prompt_tokens"] == 42
    assert usage["completion_tokens"] == 58
    assert usage["total_tokens"] == 100
    adapter.shutdown()


# ══════════════════════════════════════════════════════════════════════════════
# Category B: Pilot Provider Tests (Mocked)
# ══════════════════════════════════════════════════════════════════════════════

def test_openai_pilot_route_through_adapter():
    mock_client = make_mock_litellm(default_content="OpenAI pilot reply")
    adapter = LiteLLMAdapter(
        backend="openai",
        model="gpt-4o-mini",
        api_key="sk-openai-pilot-key",
        litellm_client=mock_client,
    )

    assert adapter.is_available() is True
    reply = adapter.ask("Pilot 1 query")
    assert reply == "OpenAI pilot reply"

    call_kwargs = mock_client.completion.call_args[1]
    assert call_kwargs["model"] == "gpt-4o-mini"
    assert call_kwargs["api_key"] == "sk-openai-pilot-key"
    assert "api_base" not in call_kwargs
    adapter.shutdown()


def test_ollama_pilot_route_through_adapter():
    mock_client = make_mock_litellm(default_content="Ollama local reply", model="ollama_chat/llama3.2")
    adapter = LiteLLMAdapter(
        backend="ollama",
        model="llama3.2",
        api_base="http://localhost:11434",
        litellm_client=mock_client,
    )

    # Local Ollama is available without any API key
    assert adapter.is_available() is True
    reply = adapter.ask("Pilot 2 local query")
    assert reply == "Ollama local reply"

    call_kwargs = mock_client.completion.call_args[1]
    assert call_kwargs["model"] == "ollama_chat/llama3.2"
    assert call_kwargs["api_base"] == "http://localhost:11434"
    assert "api_key" not in call_kwargs
    adapter.shutdown()


def test_provider_identity_preserved_in_response():
    mock_client = make_mock_litellm()
    adapter = LiteLLMAdapter(
        backend="openai",
        model="gpt-4o-mini",
        api_key="sk-test",
        provider_name="litellm-custom-pilot",
        litellm_client=mock_client,
    )

    assert adapter.provider_name == "litellm-custom-pilot"
    assert adapter.model_name == "gpt-4o-mini"
    adapter.ask("Identity check")

    meta = adapter.get_last_response_metadata()
    assert meta["provider"] == "litellm-custom-pilot"
    assert meta["backend"] == "openai"
    adapter.shutdown()


def test_litellm_failure_does_not_affect_native_provider():
    # If LiteLLM adapter fails, native provider remains healthy and functional
    from core.providers.ollama import OllamaProvider

    mock_litellm = MagicMock()
    mock_litellm.completion.side_effect = Exception("LiteLLM crashed")
    adapter = LiteLLMAdapter(backend="ollama", api_base="http://localhost:11434", litellm_client=mock_litellm)

    with pytest.raises(LLMProviderError):
        adapter.ask("This will fail")

    # Native Ollama provider object is completely decoupled and unaffected
    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"response": "Native provider reply"}'
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        native_ollama = OllamaProvider(host="http://localhost:11434")
        native_ollama._available = True
        res = native_ollama.ask("Native query")
        assert res == "Native provider reply"

    adapter.shutdown()


# ══════════════════════════════════════════════════════════════════════════════
# Category C: Concurrency / Thread-Safety Tests (Option A)
# ══════════════════════════════════════════════════════════════════════════════

def test_concurrent_requests_use_correct_credentials():
    calls_recorded = []
    recorded_lock = threading.Lock()

    def mock_completion(**kwargs):
        with recorded_lock:
            calls_recorded.append({
                "api_key": kwargs.get("api_key"),
                "prompt": kwargs["messages"][0]["content"],
            })
        time.sleep(0.01)  # simulate brief network latency
        return MockResponse(content=f"Echo {kwargs.get('api_key')}")

    mock_client = MagicMock()
    mock_client.completion.side_effect = mock_completion

    adapter_a = LiteLLMAdapter(backend="openai", api_key="sk-alpha-111", litellm_client=mock_client)
    adapter_b = LiteLLMAdapter(backend="openai", api_key="sk-beta-222", litellm_client=mock_client)

    def worker_a(i: int):
        return adapter_a.ask(f"Req A-{i}")

    def worker_b(i: int):
        return adapter_b.ask(f"Req B-{i}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures_a = [pool.submit(worker_a, i) for i in range(5)]
        futures_b = [pool.submit(worker_b, i) for i in range(5)]
        results_a = [f.result() for f in futures_a]
        results_b = [f.result() for f in futures_b]

    assert all("sk-alpha-111" in r for r in results_a)
    assert all("sk-beta-222" in r for r in results_b)

    for record in calls_recorded:
        if record["prompt"].startswith("Req A-"):
            assert record["api_key"] == "sk-alpha-111"
        elif record["prompt"].startswith("Req B-"):
            assert record["api_key"] == "sk-beta-222"

    adapter_a.shutdown()
    adapter_b.shutdown()


def test_concurrent_requests_no_config_crosscontamination():
    mock_client = MagicMock()

    def mock_completion(**kwargs):
        return MockResponse(
            content=f"Reply from {kwargs['model']}",
            model=kwargs["model"],
        )

    mock_client.completion.side_effect = mock_completion

    adapter_1 = LiteLLMAdapter(backend="openai", model="model-one", api_key="sk-1", litellm_client=mock_client)
    adapter_2 = LiteLLMAdapter(backend="openai", model="model-two", api_key="sk-2", litellm_client=mock_client)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f1 = pool.submit(adapter_1.ask, "Ping 1")
        f2 = pool.submit(adapter_2.ask, "Ping 2")
        r1 = f1.result()
        r2 = f2.result()

    assert r1 == "Reply from model-one"
    assert r2 == "Reply from model-two"
    assert adapter_1.get_last_response_metadata()["model"] == "model-one"
    assert adapter_2.get_last_response_metadata()["model"] == "model-two"

    adapter_1.shutdown()
    adapter_2.shutdown()


def test_adapter_worker_shutdown_is_clean():
    mock_client = make_mock_litellm()
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    assert adapter.is_worker_alive() is True
    res = adapter.ask("Before shutdown")
    assert res == "Test response content"

    adapter.shutdown(wait=True, timeout=2.0)
    assert adapter.is_worker_alive() is False

    # Calling after shutdown should cleanly fail without hanging
    with pytest.raises(LLMProviderError) as exc_info:
        adapter.ask("After shutdown")

    assert "shut down" in str(exc_info.value).lower()


# ══════════════════════════════════════════════════════════════════════════════
# Category D: ProviderManager Compatibility
# ══════════════════════════════════════════════════════════════════════════════

def test_provider_manager_can_select_litellm_adapter():
    pm = ProviderManager(prefer_offline=False)

    # Verify litellm capability exists in ProviderManager
    assert "litellm" in pm._caps
    assert "litellm" in pm._instances

    # Inject a mock-ready LiteLLM adapter into ProviderManager
    mock_adapter = MagicMock()
    mock_adapter.provider_name = "litellm"
    mock_adapter.is_available.return_value = True
    pm._instances["litellm"] = mock_adapter

    # Give litellm highest task score for a custom task
    pm._caps["litellm"].task_scores["coding"] = 0.99
    pm._caps["litellm"].priority = 1
    pm._caps["litellm"].cost = 0.0

    selected, reason = pm.select_provider(task="coding")
    assert selected == "litellm"
    assert "litellm" in reason


def test_health_scoring_still_works():
    pm = ProviderManager()
    assert "litellm" in pm._health

    # Record 1 success, 1 failure
    pm.record_request("litellm", success=True, latency_s=0.25)
    pm.record_request("litellm", success=False, latency_s=0.50)

    health = pm.get_health("litellm")
    assert health is not None
    assert health.total_requests == 2
    assert health.total_failures == 1
    assert health.failure_rate == 0.5
    assert health.availability_pct == 50.0

    score = pm.score_provider("litellm", task="coding")
    assert 0.0 < score.score < 1.0
    assert score.health_score < 1.0


def test_fallback_to_native_on_litellm_failure():
    pm = ProviderManager()

    # Configure litellm as highest priority initially
    mock_litellm = MagicMock()
    mock_litellm.provider_name = "litellm"
    mock_litellm.is_available.return_value = True
    pm._instances["litellm"] = mock_litellm

    # Configure native gemini provider as available fallback
    mock_gemini = MagicMock()
    mock_gemini.provider_name = "gemini"
    mock_gemini.is_available.return_value = True
    pm._instances["gemini"] = mock_gemini

    pm._caps["litellm"].priority = 1
    pm._caps["litellm"].cost = 0.0
    pm._caps["litellm"].task_scores["general"] = 0.99
    pm._caps["gemini"].priority = 2
    pm._caps["gemini"].cost = 0.0
    pm._caps["gemini"].task_scores["general"] = 0.95

    # First selection chooses litellm
    sel1, _ = pm.select_provider(task="general")
    assert sel1 == "litellm"

    # Simulate litellm failure / quota exhaustion
    pm.mark_quota_exhausted("litellm")
    mock_litellm.is_available.return_value = False

    # Second selection falls back to native gemini
    sel2, reason = pm.select_provider(task="general")
    assert sel2 == "gemini"
    assert "gemini" in reason


def test_no_duplicate_retry_loops():
    mock_client = make_mock_litellm()
    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    adapter.ask("Check retry settings")
    call_kwargs = mock_client.completion.call_args[1]
    # num_retries MUST be 0 so LiteLLM never executes duplicate retries
    assert call_kwargs["num_retries"] == 0
    adapter.shutdown()


# ══════════════════════════════════════════════════════════════════════════════
# Category E: Streaming Tests
# ══════════════════════════════════════════════════════════════════════════════

def test_streaming_chunks_delivered_in_order():
    stream_chunks = [
        MockStreamChunk("The "),
        MockStreamChunk("quick "),
        MockStreamChunk("brown "),
        MockStreamChunk("fox."),
    ]
    mock_client = MagicMock()
    mock_client.completion.return_value = iter(stream_chunks)

    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    generator = adapter.chat_stream([{"role": "user", "content": "Stream test"}])
    collected = list(generator)

    assert collected == ["The ", "quick ", "brown ", "fox."]
    assert "".join(collected) == "The quick brown fox."
    adapter.shutdown()


def test_streaming_failure_not_reported_as_success():
    def failing_stream():
        yield MockStreamChunk("Initial text ")
        raise RuntimeError("Mid-stream connection abort")

    mock_client = MagicMock()
    mock_client.completion.return_value = failing_stream()

    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    generator = adapter.chat_stream([{"role": "user", "content": "Stream test"}])

    chunks = []
    with pytest.raises(LLMProviderError) as exc_info:
        for chunk in generator:
            chunks.append(chunk)

    assert chunks == ["Initial text "]
    assert exc_info.value.category in (
        ProviderErrorCategory.UNKNOWN_ERROR,
        ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
        ProviderErrorCategory.NETWORK_ERROR,
    )
    adapter.shutdown()


def test_streaming_timeout_handled():
    def timeout_stream():
        yield MockStreamChunk("Chunk 1 ")
        raise TimeoutError("Streaming socket timed out")

    mock_client = MagicMock()
    mock_client.completion.return_value = timeout_stream()

    adapter = LiteLLMAdapter(backend="openai", api_key="sk-test", litellm_client=mock_client)

    generator = adapter.chat_stream([{"role": "user", "content": "Stream timeout test"}])

    with pytest.raises(LLMProviderError) as exc_info:
        list(generator)

    assert exc_info.value.category == ProviderErrorCategory.TIMEOUT
    adapter.shutdown()
