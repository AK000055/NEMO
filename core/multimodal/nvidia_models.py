"""
core/multimodal/nvidia_models.py
=================================
Data-driven NVIDIA specialized model registration.

Design rules
------------
* ALL model descriptors are declared as plain data (no if/else on model name).
* Adding a new model requires ONLY a new descriptor entry in _NVIDIA_DESCRIPTORS.
* No provider-specific routing logic here — ModelRouter handles selection.
* access_type metadata is INFORMATIONAL. Runtime eligibility is determined
  by ProviderManager health, not by this file.
* All models are registered with experimental=True until NVIDIA confirms
  stable API availability.
* Models primarily requiring local NIM containers are registered with
  enabled=False by default — they work when the user configures a local endpoint.
* Free-tier / hosted availability can change — never hardcoded as permanent.
"""
from __future__ import annotations

import logging
from typing import List, Optional, TYPE_CHECKING

from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.multimodal.defaults  import (
    NVIDIA_ACCESS_HOSTED,
    NVIDIA_ACCESS_NIM,
    NVIDIA_ACCESS_OPEN,
    ENDPOINT_OPENAI_COMPAT,
    ENDPOINT_CUSTOM,
    ENDPOINT_GRPC,
)

if TYPE_CHECKING:
    from core.models.registry import ModelRegistry

_log = logging.getLogger("orbit.multimodal.nvidia_models")

C = ModelCapability  # shorthand


# ── Descriptor table — all NVIDIA specialized models ─────────────────────────
# Fields:
#   access_type  : INFORMATIONAL — runtime eligibility from ProviderManager
#   endpoint_type: API schema used
#   enabled      : False for self-hosted NIM (requires local GPU + Docker)
#                  True  for hosted API models (integrate.api.nvidia.com)
# ─────────────────────────────────────────────────────────────────────────────

_NVIDIA_DESCRIPTORS: List[ModelDescriptor] = [

    # ── Nemotron OCR v2 ───────────────────────────────────────────────────────
    # Multilingual OCR + reading order. Self-hosted NIM only.
    # YOLOX-based detector + recognizer + relational model.
    ModelDescriptor(
        model_id     = "nvidia/nemotron-ocr-v2",
        display_name = "Nemotron OCR v2",
        provider     = "nvidia",
        capabilities = frozenset({C.OCR, C.LAYOUT_ANALYSIS}),
        modalities_in  = frozenset({"image", "document"}),
        modalities_out = frozenset({"text"}),
        context_window             = None,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,   # returns structured JSON
        priority                   = 3,
        enabled                    = False,  # self-hosted NIM required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_NIM,
            "endpoint_type":      ENDPOINT_CUSTOM,
            "endpoint_path":      "/v1/infer",
            "description":        "Multilingual OCR with reading-order analysis",
            "huggingface_id":     "nvidia/nemotron-ocr-v2",
            "availability_status": "nim_container",
        },
    ),

    # ── Nemotron Page Elements v3 ─────────────────────────────────────────────
    # YOLOX-based page element detection: tables, charts, titles, headers, text.
    # Pre-processing step — does NOT perform OCR or semantic understanding.
    ModelDescriptor(
        model_id     = "nvidia/nemotron-page-elements-v3",
        display_name = "Nemotron Page Elements v3",
        provider     = "nvidia",
        capabilities = frozenset({C.LAYOUT_ANALYSIS, C.DOCUMENT_UNDERSTANDING}),
        modalities_in  = frozenset({"image", "document"}),
        modalities_out = frozenset({"text"}),
        context_window             = None,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 3,
        enabled                    = False,  # self-hosted NIM required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_NIM,
            "endpoint_type":      ENDPOINT_CUSTOM,
            "endpoint_path":      "/v1/page-elements",
            "description":        "YOLOX page element detector: tables, charts, titles, headers, text",
            "note":               "Detection only — not OCR, not semantic understanding",
            "availability_status": "nim_container",
        },
    ),

    # ── Nemotron Table Structure v1 ───────────────────────────────────────────
    # YOLOX-based table structure decomposition: cells, rows, columns, merged cells.
    # Produces bounding coordinates. Does NOT extract text values (needs OCR).
    ModelDescriptor(
        model_id     = "nvidia/nemotron-table-structure-v1",
        display_name = "Nemotron Table Structure v1",
        provider     = "nvidia",
        capabilities = frozenset({C.TABLE_STRUCTURE}),
        modalities_in  = frozenset({"image"}),
        modalities_out = frozenset({"text"}),
        context_window             = None,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 3,
        enabled                    = False,  # self-hosted NIM required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_NIM,
            "endpoint_type":      ENDPOINT_CUSTOM,
            "description":        "Structural decomposition of tables: cells, rows, columns, coordinates",
            "note":               "Structure detection only — pair with OCR for text extraction",
            "availability_status": "nim_container",
        },
    ),

    # ── Nemotron Graphic Elements v1 ─────────────────────────────────────────
    # YOLOX-based detection of graphic elements in charts/figures.
    # Detects element bounding boxes — does NOT perform chart reasoning.
    ModelDescriptor(
        model_id     = "nvidia/nemotron-graphic-elements-v1",
        display_name = "Nemotron Graphic Elements v1",
        provider     = "nvidia",
        capabilities = frozenset({C.GRAPHIC_DETECTION}),
        modalities_in  = frozenset({"image"}),
        modalities_out = frozenset({"text"}),
        context_window             = None,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 3,
        enabled                    = False,  # self-hosted NIM required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_NIM,
            "endpoint_type":      ENDPOINT_CUSTOM,
            "description":        "Chart graphic element detection: titles, legends, axes, data annotations",
            "note":               "Object detection only — not semantic chart understanding",
            "availability_status": "nim_container",
        },
    ),

    # ── Llama Nemotron Rerank 1B v2 ───────────────────────────────────────────
    # Text reranker for RAG pipelines. Hosted API available.
    ModelDescriptor(
        model_id     = "nvidia/llama-nemotron-rerank-1b-v2",
        display_name = "Llama Nemotron Rerank 1B v2",
        provider     = "nvidia",
        capabilities = frozenset({C.RERANKING, C.EMBEDDINGS}),
        modalities_in  = frozenset({"text"}),
        modalities_out = frozenset({"text"}),
        context_window             = 8192,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 2,
        enabled                    = True,   # hosted API
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_HOSTED,
            "endpoint_type":      ENDPOINT_OPENAI_COMPAT,
            "base_url":           "https://integrate.api.nvidia.com/v1",
            "description":        "NeMo Retriever text reranker for RAG pipelines",
            "availability_status": "hosted_api",
        },
    ),

    # ── Llama Nemotron Rerank VL 1B v2 ───────────────────────────────────────
    # Vision-Language reranker for multimodal RAG. Hosted API.
    ModelDescriptor(
        model_id     = "nvidia/llama-nemotron-rerank-vl-1b-v2",
        display_name = "Llama Nemotron Rerank VL 1B v2",
        provider     = "nvidia",
        capabilities = frozenset({C.RERANKING, C.VISION}),
        modalities_in  = frozenset({"text", "image"}),
        modalities_out = frozenset({"text"}),
        context_window             = 8192,
        supports_streaming         = False,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 2,
        enabled                    = True,   # hosted API
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_HOSTED,
            "endpoint_type":      ENDPOINT_OPENAI_COMPAT,
            "base_url":           "https://integrate.api.nvidia.com/v1",
            "description":        "NeMo Retriever vision-language reranker for multimodal RAG",
            "availability_status": "hosted_api",
        },
    ),

    # ── Nemotron 3.5 ASR Streaming 0.6B ─────────────────────────────────────
    # 600M Cache-Aware FastConformer-RNNT. 40 languages. Open weights + NIM.
    # Uses gRPC streaming — not OpenAI-compat. enabled=False: requires NIM setup.
    ModelDescriptor(
        model_id     = "nvidia/nemotron-3.5-asr-streaming-0.6b",
        display_name = "Nemotron 3.5 ASR Streaming 0.6B",
        provider     = "nvidia",
        capabilities = frozenset({C.SPEECH_TO_TEXT, C.SPEECH_UNDERSTANDING}),
        modalities_in  = frozenset({"audio"}),
        modalities_out = frozenset({"text"}),
        context_window             = None,
        supports_streaming         = True,
        supports_tools             = False,
        supports_structured_output = True,
        priority                   = 3,
        enabled                    = False,  # NIM or local inference required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_OPEN,
            "endpoint_type":      ENDPOINT_GRPC,
            "description":        "Cache-aware streaming ASR: 40 languages, 600M params",
            "huggingface_id":     "nvidia/nemotron-3.5-asr-streaming-0.6b",
            "parameters":         "600M",
            "languages":          40,
            "availability_status": "open_weights_or_nim",
        },
    ),

    # ── Nemotron VoiceChat ────────────────────────────────────────────────────
    # End-to-end full-duplex voice conversation. 11B params.
    # Unified ASR + LLM + TTS — not a cascaded stack.
    ModelDescriptor(
        model_id     = "nvidia/nemotron-voicechat",
        display_name = "Nemotron VoiceChat",
        provider     = "nvidia",
        capabilities = frozenset({
            C.SPEECH_TO_TEXT, C.TEXT_TO_SPEECH, C.SPEECH_UNDERSTANDING,
        }),
        modalities_in  = frozenset({"audio", "text"}),
        modalities_out = frozenset({"audio", "text"}),
        context_window             = None,
        supports_streaming         = True,
        supports_tools             = False,
        supports_structured_output = False,
        priority                   = 3,
        enabled                    = False,  # NIM required
        experimental               = True,
        metadata = {
            "access_type":        NVIDIA_ACCESS_NIM,
            "endpoint_type":      ENDPOINT_CUSTOM,
            "description":        "Full-duplex end-to-end voice conversation (11B)",
            "parameters":         "11B",
            "note":               "Unified ASR+LLM+TTS — not a cascaded stack",
            "availability_status": "nim_container",
        },
    ),

    # ── Llama 3.2 NV VLM 1.0 ─────────────────────────────────────────────────
    # Vision-language model. Hosted API (OpenAI-compat). Stable (not experimental).
    ModelDescriptor(
        model_id     = "nvidia/llama-3.2-nv-vlm-1.0-hf",
        display_name = "Llama 3.2 NV VLM 1.0",
        provider     = "nvidia",
        capabilities = frozenset({
            C.VISION, C.REASONING, C.GENERAL_CHAT, C.DOCUMENT_UNDERSTANDING,
        }),
        modalities_in  = frozenset({"text", "image"}),
        modalities_out = frozenset({"text"}),
        context_window             = 128000,
        supports_streaming         = True,
        supports_tools             = True,
        supports_structured_output = True,
        priority                   = 2,
        enabled                    = True,   # hosted API
        experimental               = False,
        metadata = {
            "access_type":        NVIDIA_ACCESS_HOSTED,
            "endpoint_type":      ENDPOINT_OPENAI_COMPAT,
            "base_url":           "https://integrate.api.nvidia.com/v1",
            "description":        "Llama 3.2 fine-tuned by NVIDIA for vision-language tasks",
            "availability_status": "hosted_api",
        },
    ),

    # ── Meta Llama 3.1 70B Instruct (via NVIDIA NIM hosted) ─────────────────
    # Text-only reasoning/coding model. Stable hosted API.
    ModelDescriptor(
        model_id     = "meta/llama-3.1-70b-instruct",
        display_name = "Llama 3.1 70B Instruct (NVIDIA NIM)",
        provider     = "nvidia",
        capabilities = frozenset({
            C.REASONING, C.GENERAL_CHAT, C.CODING,
            C.PLANNING, C.TOOL_USE, C.SUMMARIZATION,
        }),
        modalities_in  = frozenset({"text"}),
        modalities_out = frozenset({"text"}),
        context_window             = 131072,
        supports_streaming         = True,
        supports_tools             = True,
        supports_structured_output = True,
        priority                   = 1,
        enabled                    = True,   # hosted API
        experimental               = False,
        metadata = {
            "access_type":        NVIDIA_ACCESS_HOSTED,
            "endpoint_type":      ENDPOINT_OPENAI_COMPAT,
            "base_url":           "https://integrate.api.nvidia.com/v1",
            "description":        "Meta Llama 3.1 70B served via NVIDIA NIM hosted API",
            "availability_status": "hosted_api",
        },
    ),
]


def register_nvidia_specialized_models(
    registry: "ModelRegistry",
    skip_already_registered: bool = True,
) -> int:
    """
    Register all NVIDIA specialized model descriptors into ModelRegistry.

    Parameters
    ----------
    registry : ModelRegistry
        The shared model registry to register into.
    skip_already_registered : bool
        If True (default), silently skip descriptors that are already
        registered. If False, raises ValueError on duplicates.

    Returns
    -------
    int
        Number of newly registered descriptors.
    """
    registered = 0
    for descriptor in _NVIDIA_DESCRIPTORS:
        if registry.is_registered(descriptor.provider, descriptor.model_id):
            if skip_already_registered:
                _log.debug(
                    "[NVIDIA_MODELS] Already registered: %s/%s — skipping.",
                    descriptor.provider, descriptor.model_id,
                )
                continue
            else:
                raise ValueError(
                    f"Model already registered: {descriptor.provider}/{descriptor.model_id}"
                )
        try:
            registry.register(descriptor)
            registered += 1
            _log.debug(
                "[NVIDIA_MODELS] Registered: %s (enabled=%s experimental=%s)",
                descriptor.model_id, descriptor.enabled, descriptor.experimental,
            )
        except Exception as exc:
            _log.warning(
                "[NVIDIA_MODELS] Failed to register %s: %s",
                descriptor.model_id, exc,
            )
    _log.info(
        "[NVIDIA_MODELS] Registration complete. %d models registered.", registered,
    )
    return registered


def get_nvidia_descriptor_by_id(model_id: str) -> Optional[ModelDescriptor]:
    """Return the raw descriptor for a given model_id, or None if not found."""
    for d in _NVIDIA_DESCRIPTORS:
        if d.model_id == model_id:
            return d
    return None


def list_nvidia_model_ids() -> List[str]:
    """Return all NVIDIA model IDs in the descriptor table."""
    return [d.model_id for d in _NVIDIA_DESCRIPTORS]
