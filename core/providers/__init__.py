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
    NVIDIAProvider    — NVIDIA NIM (activate with NVIDIA_API_KEY)
    PROVIDER_REGISTRY — name → class mapping for dynamic instantiation
"""

from core.providers.base            import LLMProvider
from core.providers.gemini          import GeminiProvider
from core.providers.ollama          import OllamaProvider
from core.providers.openai_provider import OpenAIProvider
from core.providers.claude          import ClaudeProvider
from core.providers.nvidia          import NVIDIAProvider

# Registry used by LLMEngine and ProviderManager to resolve names → classes.
# Add new providers here — no other file needs modification.
PROVIDER_REGISTRY: dict[str, type[LLMProvider]] = {
    "gemini": GeminiProvider,
    "ollama": OllamaProvider,
    "openai": OpenAIProvider,
    "claude": ClaudeProvider,
    "nvidia": NVIDIAProvider,
}

__all__ = [
    "LLMProvider",
    "GeminiProvider",
    "OllamaProvider",
    "OpenAIProvider",
    "ClaudeProvider",
    "NVIDIAProvider",
    "PROVIDER_REGISTRY",
]
