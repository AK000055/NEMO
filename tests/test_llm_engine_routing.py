"""
tests/test_llm_engine_routing.py
==================================
Integration tests for LLMEngine Phase 8B routing extensions.
All tests use mocks — no network calls, no API keys required.
"""
import pytest
from unittest.mock import MagicMock, patch


class TestLLMEngineRoutingMode:
    def setup_method(self):
        """Create an LLMEngine with a mocked provider."""
        with patch("core.llm_engine._load_config", return_value={
            "default_llm": "gemini",
            "gemini_model": "gemini-2.0-flash-lite",
        }):
            with patch("core.providers.PROVIDER_REGISTRY", {}):
                from core.llm_engine import LLMEngine
                self.engine = LLMEngine.__new__(LLMEngine)
                self.engine._legacy_model = "test"
                self.engine.verbose = False
                self.engine._config = {"default_llm": "gemini", "gemini_model": "gemini-2.0-flash-lite"}
                self.engine._provider = None
                self.engine._model_router = None
                from core.model_routing.modes import RoutingMode
                self.engine._routing_mode = RoutingMode.MANUAL

    def test_default_routing_mode_is_manual(self):
        mode = self.engine.get_routing_mode()
        assert mode == "manual"

    def test_set_routing_mode_to_auto(self):
        result = self.engine.set_routing_mode("auto")
        assert result is True
        assert self.engine.get_routing_mode() == "auto"

    def test_set_routing_mode_to_manual(self):
        self.engine.set_routing_mode("auto")
        result = self.engine.set_routing_mode("manual")
        assert result is True
        assert self.engine.get_routing_mode() == "manual"

    def test_set_routing_mode_unknown_returns_false(self):
        result = self.engine.set_routing_mode("invalid-mode")
        assert result is False
        assert self.engine.get_routing_mode() == "manual"  # unchanged

    def test_set_routing_mode_accepts_routing_mode_enum(self):
        from core.model_routing.modes import RoutingMode
        result = self.engine.set_routing_mode(RoutingMode.AUTO)
        assert result is True
        assert self.engine.get_routing_mode() == "auto"

    def test_get_routing_mode_when_attr_missing(self):
        del self.engine._routing_mode
        mode = self.engine.get_routing_mode()
        assert mode == "manual"  # safe fallback


class TestAskForCapabilityManualMode:
    """In MANUAL mode, ask_for_capability() must behave identically to ask()."""

    def _make_engine(self, ask_return="MANUAL_RESPONSE"):
        with patch("core.llm_engine._load_config", return_value={"default_llm": "gemini"}):
            from core.llm_engine import LLMEngine
            engine = LLMEngine.__new__(LLMEngine)
            engine._legacy_model = "test"
            engine.verbose = False
            engine._config = {"default_llm": "gemini"}
            engine._provider = MagicMock()
            engine._provider.ask.return_value = ask_return
            engine._provider.is_available.return_value = True
            engine._provider.provider_name = "gemini"
            engine._model_router = None
            from core.model_routing.modes import RoutingMode
            engine._routing_mode = RoutingMode.MANUAL
        return engine

    def test_manual_mode_calls_ask(self):
        engine = self._make_engine("manual-response")
        from core.models.capabilities import ModelCapability
        result = engine.ask_for_capability(ModelCapability.CODING, "Write a function")
        # In manual mode, must call provider.ask()
        engine._provider.ask.assert_called()

    def test_chat_for_capability_manual_mode_calls_chat(self):
        engine = self._make_engine()
        engine._provider.chat = MagicMock(return_value="chat-response")
        from core.models.capabilities import ModelCapability
        result = engine.chat_for_capability(
            ModelCapability.GENERAL_CHAT,
            [{"role": "user", "content": "hello"}],
        )
        engine._provider.chat.assert_called()

    def test_get_routing_stats_returns_empty_when_no_router(self):
        engine = self._make_engine()
        stats = engine.get_routing_stats()
        assert stats == {}


class TestAskForCapabilityAutoMode:
    """In AUTO mode, ask_for_capability() must go through ModelRouter."""

    def _make_auto_engine(self):
        with patch("core.llm_engine._load_config", return_value={"default_llm": "gemini"}):
            from core.llm_engine import LLMEngine
            engine = LLMEngine.__new__(LLMEngine)
            engine._legacy_model = "test"
            engine.verbose = False
            engine._config = {"default_llm": "gemini"}
            engine._provider = MagicMock()
            engine._provider.is_available.return_value = True
            engine._provider.provider_name = "gemini"
            engine._model_router = None
            from core.model_routing.modes import RoutingMode
            engine._routing_mode = RoutingMode.AUTO
        return engine

    def test_auto_mode_degrades_gracefully_when_router_unavailable(self):
        """If _ensure_model_router returns None, must fall back to ask()."""
        engine = self._make_auto_engine()
        engine._provider.ask.return_value = "fallback-response"

        with patch.object(engine, "_ensure_model_router", return_value=None):
            from core.models.capabilities import ModelCapability
            result = engine.ask_for_capability(ModelCapability.CODING, "test prompt")
        # Fell back to self.ask()
        assert result == "fallback-response"

    def test_auto_mode_uses_router_when_available(self):
        """In AUTO mode with router available, must use router.execute_routed()."""
        engine = self._make_auto_engine()
        engine._provider.ask.return_value = "provider-response"

        mock_router = MagicMock()
        mock_router.execute_routed.return_value = ("routed-response", MagicMock(success=True))

        with patch.object(engine, "_ensure_model_router", return_value=mock_router):
            from core.models.capabilities import ModelCapability
            result = engine.ask_for_capability(ModelCapability.CODING, "test prompt")

        mock_router.execute_routed.assert_called_once()
        assert result == "routed-response"

    def test_auto_chat_uses_router_when_available(self):
        engine = self._make_auto_engine()
        engine._provider.chat.return_value = "chat-response"

        mock_router = MagicMock()
        mock_router.execute_routed.return_value = ("routed-chat", MagicMock(success=True))

        with patch.object(engine, "_ensure_model_router", return_value=mock_router):
            from core.models.capabilities import ModelCapability
            result = engine.chat_for_capability(
                ModelCapability.GENERAL_CHAT,
                [{"role": "user", "content": "hello"}],
            )
        mock_router.execute_routed.assert_called_once()
        assert result == "routed-chat"


class TestGetRoutingStats:
    def test_returns_empty_dict_when_no_router(self):
        with patch("core.llm_engine._load_config", return_value={"default_llm": "gemini"}):
            from core.llm_engine import LLMEngine
            engine = LLMEngine.__new__(LLMEngine)
            engine._provider = None
            engine._model_router = None
            engine.verbose = False
            engine._config = {}
            from core.model_routing.modes import RoutingMode
            engine._routing_mode = RoutingMode.MANUAL

        stats = engine.get_routing_stats()
        assert stats == {}

    def test_returns_router_stats_when_router_present(self):
        with patch("core.llm_engine._load_config", return_value={"default_llm": "gemini"}):
            from core.llm_engine import LLMEngine
            engine = LLMEngine.__new__(LLMEngine)
            engine._provider = None
            engine.verbose = False
            engine._config = {}
            from core.model_routing.modes import RoutingMode
            engine._routing_mode = RoutingMode.MANUAL

        mock_router = MagicMock()
        mock_router.get_routing_stats.return_value = {"total_routing_requests": 5}
        engine._model_router = mock_router

        stats = engine.get_routing_stats()
        assert stats["total_routing_requests"] == 5


class TestManualModeExistingBehaviorUnchanged:
    """Verify that all existing LLMEngine methods are unaffected by Phase 8B."""

    def test_ask_not_intercepted_in_manual_mode(self):
        """ask() must not call ModelRouter in MANUAL mode."""
        with patch("core.llm_engine._load_config", return_value={"default_llm": "gemini"}):
            from core.llm_engine import LLMEngine
            engine = LLMEngine.__new__(LLMEngine)
            engine._legacy_model = "test"
            engine.verbose = False
            engine._config = {"default_llm": "gemini"}
            engine._provider = MagicMock()
            engine._provider.ask.return_value = "direct-ask-response"
            engine._provider.is_available.return_value = True
            engine._model_router = None
            from core.model_routing.modes import RoutingMode
            engine._routing_mode = RoutingMode.MANUAL

        result = engine.ask("any prompt")
        # ask() should use provider directly, not go through router
        engine._provider.ask.assert_called_once_with("any prompt")
        assert result == "direct-ask-response"
