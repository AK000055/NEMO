"""
ORBIT — core/models/capabilities.py
=====================================
Centralized model capability taxonomy.

All capability constants live here — no arbitrary strings scattered
through the codebase. ModelCapability.UNKNOWN is provided for
graceful handling of unknown/future capabilities.

Skill capabilities (in core/skills/) are a SEPARATE concept and
MUST NOT be merged with model capabilities.
"""
from __future__ import annotations

from enum import Enum, auto


class ModelCapability(Enum):
    """
    Capability taxonomy for ORBIT model descriptors.

    Only stable, verified capabilities are listed here. Adding a new
    capability does not require changing ModelRegistry selection logic.

    Text / language
    ---------------
    GENERAL_CHAT       — General-purpose conversation and Q&A
    REASONING          — Logical reasoning, chain-of-thought, math
    CODING             — Code generation, debugging, completion
    PLANNING           — Multi-step task decomposition
    LONG_CONTEXT       — Supports large context windows (>32K tokens)
    SUMMARIZATION      — Long-text condensation
    TOOL_USE           — Native function/tool calling
    STRUCTURED_OUTPUT  — Reliable JSON / schema-constrained output

    Multimodal
    ----------
    VISION             — Image understanding (visual question answering)
    OCR                — Text extraction from images
    DOCUMENT_UNDERSTANDING — Complex document layout + content analysis
    TABLE_EXTRACTION   — Structured table detection and extraction
    LAYOUT_ANALYSIS    — Page element detection and classification
    EMBEDDINGS         — Semantic embedding generation

    Audio / speech
    --------------
    SPEECH_TO_TEXT     — Audio transcription
    TEXT_TO_SPEECH     — Speech synthesis

    Media generation
    ----------------
    IMAGE_GENERATION   — Text-to-image synthesis
    VIDEO_GENERATION   — Text-to-video synthesis
    LIPSYNC            — Audio-driven lip synchronization

    Special
    -------
    UNKNOWN            — Capability not yet verified or classified

    Phase 14 additions
    ------------------
    TABLE_STRUCTURE    — Structural decomposition: rows, columns, cells,
                         merged cells, bounding coordinates. Distinct from
                         TABLE_EXTRACTION (which yields text values).
    GRAPHIC_DETECTION  — Object-level detection of charts, diagrams,
                         figures, illustrations within images / pages.
                         Distinct from VISION (semantic QA) and
                         CHART_UNDERSTANDING (semantic chart reasoning).
    CHART_UNDERSTANDING — Semantic understanding of chart content: axes,
                          legends, data points, trend interpretation.
                          Requires multimodal reasoning, not just detection.
    VIDEO_UNDERSTANDING — Temporal frame analysis, scene understanding,
                          action recognition. Distinct from VIDEO_GENERATION.
    RERANKING          — Re-rank a list of retrieved passages/evidence by
                         relevance to a query. Distinct from EMBEDDINGS
                         (which generates vector representations).
    SPEECH_UNDERSTANDING — Semantic understanding of spoken content beyond
                           raw transcription; includes intent, sentiment,
                           dialogue state. Distinct from SPEECH_TO_TEXT.
    """
    # Text / language
    GENERAL_CHAT        = auto()
    REASONING           = auto()
    CODING              = auto()
    PLANNING            = auto()
    LONG_CONTEXT        = auto()
    SUMMARIZATION       = auto()
    TOOL_USE            = auto()
    STRUCTURED_OUTPUT   = auto()

    # Multimodal
    VISION              = auto()
    OCR                 = auto()
    DOCUMENT_UNDERSTANDING = auto()
    TABLE_EXTRACTION    = auto()
    LAYOUT_ANALYSIS     = auto()
    EMBEDDINGS          = auto()

    # Audio / speech
    SPEECH_TO_TEXT      = auto()
    TEXT_TO_SPEECH      = auto()

    # Media generation
    IMAGE_GENERATION    = auto()
    VIDEO_GENERATION    = auto()
    LIPSYNC             = auto()

    # Special
    UNKNOWN             = auto()

    # ── Phase 14 additions (appended — existing ordinals unchanged) ───────────
    TABLE_STRUCTURE      = auto()   # cell/row/col layout detection
    GRAPHIC_DETECTION    = auto()   # chart/diagram/figure bounding-box detection
    CHART_UNDERSTANDING  = auto()   # semantic chart reasoning
    VIDEO_UNDERSTANDING  = auto()   # temporal frame / scene analysis
    RERANKING            = auto()   # passage relevance re-ranking
    SPEECH_UNDERSTANDING = auto()   # intent/sentiment/dialogue from speech
