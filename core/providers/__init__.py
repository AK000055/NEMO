"""
ORBIT — core/providers/__init__.py
====================================
Provider package for the LLM Abstraction Layer.

Exports:
    LLMProvider       — abstract base class
    GeminiProvider    — Google Gemini (default, free)
    OllamaProvider    — local Ollama inference (optional)
    OpenAIProvider    — OpenAI (stub, activate with OPENAI_API_KEY)
    ClaudeProvider    — Anthropic Claude (stub, activate with ANTHROPIC_API_KEY)
    PROVIDER_REGISTRY — name → class mapping for dynamic instantiation
"""

from core.providers.base            import LLMProvider
from core.providers.gemini          import GeminiProvider
from core.providers.ollama          import OllamaProvider
from core.providers.openai_provider import OpenAIProvider
from core.providers.claude          import ClaudeProvider

# Registry used by LLMEngine to resolve "gemini" → GeminiProvider etc.
PROVIDER_REGISTRY: dict[str, type[LLMProvider]] = {
    "gemini": GeminiProvider,
    "ollama": OllamaProvider,
    "openai": OpenAIProvider,
    "claude": ClaudeProvider,
}

__all__ = [
    "LLMProvider",
    "GeminiProvider",
    "OllamaProvider",
    "OpenAIProvider",
    "ClaudeProvider",
    "PROVIDER_REGISTRY",
]
