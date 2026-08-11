"""
core/multimodal/capabilities.py
================================
MultimodalCapabilityMap — translates multimodal pipeline requirements
into ModelCapability sets for routing.

Design rules
------------
* This is a translation layer ONLY — not a routing policy.
* All routing decisions remain with ModelRouter.
* Maps are static — adding a future capability requires only a dict entry,
  not any change to router, pipeline, or provider code.
* Never contains provider-specific logic.
"""
from __future__ import annotations

from typing import FrozenSet

from core.models.capabilities import ModelCapability

# ── Pipeline → required ModelCapability mapping ───────────────────────────────
# Each key is a pipeline / modality name.
# Values are the minimum capabilities the selected model MUST have.

PIPELINE_CAPABILITY_REQUIREMENTS: dict = {
    # Visual
    "image":            frozenset({ModelCapability.VISION}),
    "ocr":              frozenset({ModelCapability.OCR}),
    "layout":           frozenset({ModelCapability.LAYOUT_ANALYSIS}),
    "table_structure":  frozenset({ModelCapability.TABLE_STRUCTURE}),
    "table_extraction": frozenset({ModelCapability.TABLE_EXTRACTION}),
    "graphic":          frozenset({ModelCapability.GRAPHIC_DETECTION}),
    "chart":            frozenset({ModelCapability.CHART_UNDERSTANDING}),
    # Audio
    "audio":            frozenset({ModelCapability.SPEECH_TO_TEXT}),
    "voice":            frozenset({ModelCapability.SPEECH_TO_TEXT, ModelCapability.TEXT_TO_SPEECH}),
    "speech_understanding": frozenset({ModelCapability.SPEECH_UNDERSTANDING}),
    # Document
    "document":         frozenset({ModelCapability.DOCUMENT_UNDERSTANDING}),
    # Video
    "video":            frozenset({ModelCapability.VIDEO_UNDERSTANDING}),
    # Retrieval
    "reranking":        frozenset({ModelCapability.RERANKING}),
    "embedding":        frozenset({ModelCapability.EMBEDDINGS}),
    # Generation
    "image_generation": frozenset({ModelCapability.IMAGE_GENERATION}),
    "lipsync":          frozenset({ModelCapability.LIPSYNC}),
}


def get_required_capabilities(pipeline_name: str) -> FrozenSet[ModelCapability]:
    """
    Return the required ModelCapability set for a named pipeline.

    Returns an empty frozenset for unknown pipeline names (caller must handle).
    """
    return PIPELINE_CAPABILITY_REQUIREMENTS.get(pipeline_name, frozenset())


def pipeline_for_capabilities(caps: FrozenSet[ModelCapability]) -> str:
    """
    Reverse lookup: given a set of capabilities, return the most specific
    pipeline name. Returns 'unknown' if no match found.
    """
    # Find the most specific match (highest overlap)
    best      = "unknown"
    best_score = 0
    for name, req in PIPELINE_CAPABILITY_REQUIREMENTS.items():
        if req and req <= caps:
            score = len(req)
            if score > best_score:
                best       = name
                best_score = score
    return best
