"""
ORBIT — core/models/builtin_models.py
========================================
Initial curated model registrations for Phase 8A.

Registers 5 verified NVIDIA NIM models plus configured Gemini and Ollama
models. Called once at startup (lazy, non-blocking).

NVIDIA Model Verification
--------------------------
All 5 NVIDIA model IDs verified against NVIDIA API Catalog (build.nvidia.com)
as of Phase 8A. All use chat/completions (OpenAI-compatible) endpoint.

Security note
-------------
This file contains ZERO API keys, secrets, or authentication data.
All fields are public model metadata only.
"""
from __future__ import annotations

import logging
from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.models.registry     import ModelRegistry

_log = logging.getLogger("orbit.models.builtin")

_NVIDIA_MODELS = [
    ModelDescriptor(
        model_id="meta/llama-3.1-70b-instruct",
        display_name="Llama 3.1 70B Instruct (NVIDIA)",
        provider="nvidia",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.REASONING,
            ModelCapability.CODING, ModelCapability.PLANNING,
            ModelCapability.SUMMARIZATION, ModelCapability.LONG_CONTEXT,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=128_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=False, priority=1, enabled=True, experimental=False,
        metadata={"family": "llama3", "parameter_size": "70B",
                  "api_style": "chat_completions", "source": "meta"},
    ),
    ModelDescriptor(
        model_id="nvidia/llama-3.1-nemotron-70b-instruct",
        display_name="Llama 3.1 Nemotron 70B Instruct",
        provider="nvidia",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.REASONING,
            ModelCapability.PLANNING, ModelCapability.CODING,
            ModelCapability.SUMMARIZATION, ModelCapability.LONG_CONTEXT,
            ModelCapability.TOOL_USE,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=128_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=True, priority=2, enabled=True, experimental=False,
        metadata={"family": "nemotron", "parameter_size": "70B",
                  "api_style": "chat_completions", "source": "nvidia"},
    ),
    ModelDescriptor(
        model_id="deepseek-ai/deepseek-r1",
        display_name="DeepSeek R1 (Reasoning)",
        provider="nvidia",
        capabilities=frozenset({
            ModelCapability.REASONING, ModelCapability.CODING,
            ModelCapability.PLANNING, ModelCapability.GENERAL_CHAT,
            ModelCapability.SUMMARIZATION,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=64_000, supports_streaming=True, supports_tools=False,
        supports_structured_output=False, priority=3, enabled=True, experimental=False,
        metadata={"family": "deepseek-r1", "parameter_size": "671B",
                  "api_style": "chat_completions", "source": "deepseek-ai",
                  "note": "Extended chain-of-thought reasoning model"},
    ),
    ModelDescriptor(
        model_id="qwen/qwen2.5-coder-32b-instruct",
        display_name="Qwen 2.5 Coder 32B Instruct",
        provider="nvidia",
        capabilities=frozenset({
            ModelCapability.CODING, ModelCapability.GENERAL_CHAT,
            ModelCapability.REASONING, ModelCapability.STRUCTURED_OUTPUT,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=32_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=True, priority=4, enabled=True, experimental=False,
        metadata={"family": "qwen2.5-coder", "parameter_size": "32B",
                  "api_style": "chat_completions", "source": "qwen"},
    ),
    ModelDescriptor(
        model_id="nvidia/llama-3.3-nemotron-super-49b-v1",
        display_name="Llama 3.3 Nemotron Super 49B v1 (Agentic)",
        provider="nvidia",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.REASONING,
            ModelCapability.PLANNING, ModelCapability.TOOL_USE,
            ModelCapability.STRUCTURED_OUTPUT, ModelCapability.CODING,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=128_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=True, priority=5, enabled=True, experimental=False,
        metadata={"family": "nemotron-super", "parameter_size": "49B",
                  "api_style": "chat_completions", "source": "nvidia",
                  "note": "Optimised for agentic and tool-use workflows"},
    ),
]

_GEMINI_MODELS = [
    ModelDescriptor(
        model_id="gemini-2.0-flash-lite",
        display_name="Gemini 2.0 Flash Lite",
        provider="gemini",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.REASONING,
            ModelCapability.CODING, ModelCapability.PLANNING,
            ModelCapability.SUMMARIZATION, ModelCapability.VISION,
            ModelCapability.TOOL_USE, ModelCapability.STRUCTURED_OUTPUT,
        }),
        modalities_in=frozenset({"text", "image"}), modalities_out=frozenset({"text"}),
        context_window=1_000_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=True, priority=1, enabled=True, experimental=False,
        metadata={"family": "gemini-2.0", "api_style": "google_genai",
                  "source": "google", "tier": "free"},
    ),
    ModelDescriptor(
        model_id="gemini-2.0-flash",
        display_name="Gemini 2.0 Flash",
        provider="gemini",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.REASONING,
            ModelCapability.CODING, ModelCapability.PLANNING,
            ModelCapability.SUMMARIZATION, ModelCapability.VISION,
            ModelCapability.TOOL_USE, ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.LONG_CONTEXT,
        }),
        modalities_in=frozenset({"text", "image"}), modalities_out=frozenset({"text"}),
        context_window=1_000_000, supports_streaming=True, supports_tools=True,
        supports_structured_output=True, priority=2, enabled=True, experimental=False,
        metadata={"family": "gemini-2.0", "api_style": "google_genai",
                  "source": "google", "tier": "free"},
    ),
]

_OLLAMA_MODELS = [
    ModelDescriptor(
        model_id="llama3.2",
        display_name="Llama 3.2 (Ollama local)",
        provider="ollama",
        capabilities=frozenset({
            ModelCapability.GENERAL_CHAT, ModelCapability.CODING,
            ModelCapability.REASONING, ModelCapability.SUMMARIZATION,
        }),
        modalities_in=frozenset({"text"}), modalities_out=frozenset({"text"}),
        context_window=128_000, supports_streaming=False, supports_tools=False,
        supports_structured_output=False, priority=1, enabled=True, experimental=False,
        metadata={"family": "llama3", "api_style": "ollama_generate",
                  "source": "meta", "offline": True},
    ),
]


def register_builtin_models(
    registry: ModelRegistry,
    *,
    nvidia: bool = True,
    gemini: bool = True,
    ollama: bool = True,
) -> int:
    """
    Register the initial curated model set into registry.
    Gracefully skips already-registered models (idempotent).
    Returns the number of models successfully registered.
    """
    registered = 0
    batches = []
    if nvidia:
        batches.extend(_NVIDIA_MODELS)
    if gemini:
        batches.extend(_GEMINI_MODELS)
    if ollama:
        batches.extend(_OLLAMA_MODELS)

    for descriptor in batches:
        try:
            registry.register(descriptor)
            registered += 1
        except ValueError:
            pass  # already registered — idempotent
        except Exception as exc:
            _log.warning(
                "builtin_models: failed to register %s/%s: %s",
                descriptor.provider, descriptor.model_id, exc,
            )

    _log.debug("builtin_models: registered %d/%d models", registered, len(batches))
    return registered
