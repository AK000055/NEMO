"""
core/multimodal/pipeline.py
============================
Multimodal pipeline implementations.

Each pipeline:
  1. Validates media via MediaValidator (already done via MediaObject).
  2. Routes via MultimodalRouter → ModelRouter (the authority).
  3. Calls provider via existing ProviderManager interface.
  4. Wraps result in MultimodalResult.
  5. NEVER fails NEMO startup — all errors produce graceful fallback results.

Pipeline hierarchy:
  MultimodalPipeline           — abstract base
    ImagePipeline              — VISION
    OCRPipeline                — OCR
    DocumentLayoutPipeline     — LAYOUT_ANALYSIS + DOCUMENT_UNDERSTANDING
    TablePipeline              — TABLE_STRUCTURE + TABLE_EXTRACTION
    GraphicDetectionPipeline   — GRAPHIC_DETECTION
    AudioPipeline              — SPEECH_TO_TEXT
    VideoPipeline              — VIDEO_UNDERSTANDING (stub only)
    VoicePipeline              — SPEECH_TO_TEXT + TEXT_TO_SPEECH
    LipSyncPipeline            — LIPSYNC (graceful degradation stub)

Design rules
------------
* No provider-specific branches inside any pipeline.
* No hardcoded model IDs.
* Provider calls go through the provider's complete() / infer() interface.
* VideoPipeline is a stub — no heavy video dependencies.
* LipSyncPipeline returns UnsupportedCapabilityResult if no LIPSYNC model available.
"""
from __future__ import annotations

import abc
import base64
import json
import logging
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from core.models.capabilities        import ModelCapability
from core.multimodal.request         import MultimodalRequest
from core.multimodal.result          import MultimodalResult, MultimodalResultBuilder
from core.multimodal.router          import MultimodalRouter
from core.multimodal.media           import MediaObject, MediaType

if TYPE_CHECKING:
    from core.provider_manager       import ProviderManager

_log = logging.getLogger("orbit.multimodal.pipeline")


# ── Base pipeline ─────────────────────────────────────────────────────────────

class MultimodalPipeline(abc.ABC):
    """Abstract base for all multimodal pipelines."""

    name:               str
    required_capability: ModelCapability

    def __init__(
        self,
        mm_router:        MultimodalRouter,
        provider_manager: Optional["ProviderManager"] = None,
    ) -> None:
        self._mm_router       = mm_router
        self._provider_manager = provider_manager

    @abc.abstractmethod
    def process(self, request: MultimodalRequest) -> MultimodalResult:
        """Process a multimodal request. Never raises."""

    def _unsupported(
        self,
        request: MultimodalRequest,
        reason: str,
    ) -> MultimodalResult:
        """Return a graceful 'unsupported capability' result."""
        b = MultimodalResultBuilder(request.request_id, self.__class__.__name__)
        b.set_error(f"Unsupported: {reason}")
        b.set_fallback(reason)
        return b.build()

    def _routing_failure(
        self,
        request:   MultimodalRequest,
        reason:    str,
        routing_ms: float,
    ) -> MultimodalResult:
        """Return a graceful routing-failure result."""
        b = MultimodalResultBuilder(request.request_id, self.__class__.__name__)
        b.set_error(f"No model available: {reason}")
        b.set_fallback(f"Routing failed: {reason}")
        b.record_routing_latency(routing_ms)
        return b.build()

    def _call_provider(
        self,
        provider_name: str,
        model_id:      str,
        prompt:        str,
        media:         Optional[MediaObject] = None,
    ) -> Optional[str]:
        """
        Call a provider through ProviderManager.

        Returns the response text, or None on failure.
        Does not raise.
        """
        if self._provider_manager is None:
            return None
        try:
            provider = self._provider_manager.get_provider(provider_name)
            if provider is None or not provider.is_available():
                return None
            return provider.complete(prompt, model=model_id)
        except Exception as exc:
            _log.debug("[PIPELINE] Provider call failed (%s/%s): %s", provider_name, model_id, exc)
            return None


# ── Image Pipeline ────────────────────────────────────────────────────────────

class ImagePipeline(MultimodalPipeline):
    """
    Visual image understanding: description, objects, text, VQA.

    Requires: ModelCapability.VISION
    Falls back gracefully if no VISION model is available.
    """
    name                = "image"
    required_capability = ModelCapability.VISION

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "ImagePipeline")
        t0 = time.perf_counter()

        # Route
        result = self._mm_router.route(request, "image")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            return self._routing_failure(request, result.reason or "no VISION model", routing_ms)

        # Build prompt
        prompt = self._build_image_prompt(request)

        # Provider call
        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        infer_ms = (time.perf_counter() - t1) * 1000
        b.record_inference_latency(infer_ms)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.85)
        else:
            b.set_error("Vision model produced no output.")
            b.set_fallback("No response from vision provider.")

        return b.build()

    @staticmethod
    def _build_image_prompt(request: MultimodalRequest) -> str:
        base = "Analyze this image and provide a detailed description including: "
        base += "what you see, any text present, objects, people, colors, and spatial relationships."
        if request.text:
            base = request.text
        if request.output_format == "json":
            base += " Respond in JSON with keys: description, objects, text_found, confidence."
        return base


# ── OCR Pipeline ──────────────────────────────────────────────────────────────

class OCRPipeline(MultimodalPipeline):
    """
    Optical Character Recognition: extract text + reading order from images/documents.

    Requires: ModelCapability.OCR
    Composition: Can follow DocumentLayoutPipeline for region-aware OCR.
    """
    name                = "ocr"
    required_capability = ModelCapability.OCR

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "OCRPipeline")
        t0 = time.perf_counter()

        result = self._mm_router.route(request, "ocr")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            return self._routing_failure(request, result.reason or "no OCR model", routing_ms)

        prompt = self._build_ocr_prompt(request)

        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        infer_ms = (time.perf_counter() - t1) * 1000
        b.record_inference_latency(infer_ms)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.9)
            if request.output_format == "json":
                try:
                    parsed = json.loads(response)
                    b.set_structured(parsed)
                except (json.JSONDecodeError, ValueError):
                    b.set_structured({"raw_text": response})
        else:
            b.set_error("OCR model produced no output.")
            b.set_fallback("No response from OCR provider.")

        return b.build()

    @staticmethod
    def _build_ocr_prompt(request: MultimodalRequest) -> str:
        prompt = (
            "Extract all text from this image/document. "
            "Preserve reading order (top-to-bottom, left-to-right). "
            "Return the extracted text."
        )
        if request.output_format == "json":
            prompt += (
                " Respond in JSON with keys: "
                "text (full extracted text), "
                "lines (list of text lines), "
                "confidence (0.0-1.0)."
            )
        if request.text:
            prompt = request.text
        return prompt


# ── Document Layout Pipeline ──────────────────────────────────────────────────

class DocumentLayoutPipeline(MultimodalPipeline):
    """
    Page element detection: headings, paragraphs, tables, figures, headers, footers.

    Requires: ModelCapability.LAYOUT_ANALYSIS
    Enriches (does NOT replace) deterministic DocumentIntelligenceEngine output.
    """
    name                = "layout"
    required_capability = ModelCapability.LAYOUT_ANALYSIS

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "DocumentLayoutPipeline")
        t0 = time.perf_counter()

        result = self._mm_router.route(request, "layout")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            return self._routing_failure(request, result.reason or "no LAYOUT model", routing_ms)

        prompt = self._build_layout_prompt(request)

        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        infer_ms = (time.perf_counter() - t1) * 1000
        b.record_inference_latency(infer_ms)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.8)
            b.set_structured({"layout_elements": response})
        else:
            b.set_error("Layout model produced no output.")
            b.set_fallback("No response from layout provider.")

        return b.build()

    @staticmethod
    def _build_layout_prompt(request: MultimodalRequest) -> str:
        prompt = (
            "Detect and classify all page elements in this document/image. "
            "For each element provide: type (heading|paragraph|table|figure|caption|"
            "header|footer|list|other), bounding area description, and content summary. "
        )
        if request.output_format == "json":
            prompt += (
                "Respond in JSON with key 'elements': list of "
                "{type, region, content_summary}."
            )
        if request.text:
            prompt = request.text
        return prompt


# ── Table Pipeline ────────────────────────────────────────────────────────────

class TablePipeline(MultimodalPipeline):
    """
    Structured table extraction: structure detection → OCR → merged output.

    Two-stage composition:
      Stage 1: TABLE_STRUCTURE (detect cells/rows/columns/coordinates)
      Stage 2: TABLE_EXTRACTION or OCR (get text values from cells)

    Each stage independently falls back.
    """
    name                = "table"
    required_capability = ModelCapability.TABLE_STRUCTURE

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "TablePipeline")
        t0 = time.perf_counter()

        # Stage 1: structure
        struct_result = self._mm_router.route(request, "table_structure")
        routing_ms    = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        structure_data: Dict[str, Any] = {}
        if struct_result.success:
            prompt1 = self._build_structure_prompt(request)
            t1 = time.perf_counter()
            media = request.media[0] if request.media else None
            struct_resp = self._call_provider(struct_result.provider, struct_result.model_id, prompt1, media)
            b.record_inference_latency((time.perf_counter() - t1) * 1000)

            if struct_resp:
                try:
                    structure_data = json.loads(struct_resp)
                except (json.JSONDecodeError, ValueError):
                    structure_data = {"raw_structure": struct_resp}
                b.set_model(struct_result.model_id, struct_result.provider)
        else:
            b.set_fallback("TABLE_STRUCTURE model unavailable — using extraction only")

        # Stage 2: text extraction (TABLE_EXTRACTION or OCR as fallback)
        extract_result = self._mm_router.route(request, "table_extraction")
        if not extract_result.success:
            extract_result = self._mm_router.route(request, "ocr")

        text_data: str = ""
        if extract_result.success:
            prompt2 = self._build_extraction_prompt(request, structure_data)
            t2 = time.perf_counter()
            media = request.media[0] if request.media else None
            extract_resp = self._call_provider(extract_result.provider, extract_result.model_id, prompt2, media)
            if extract_resp:
                text_data = extract_resp

        # Merge
        merged: Dict[str, Any] = {
            "structure":  structure_data,
            "table_text": text_data,
        }

        if text_data or structure_data:
            b.set_output_text(text_data or str(structure_data))
            b.set_structured(merged)
            b.set_confidence(0.8)
            b.set_success()
        elif struct_result.success or extract_result.success:
            b.set_error("Table models produced no output.")
            b.set_fallback("No table data extracted.")
        else:
            return self._routing_failure(request, "no table-capable model available", routing_ms)

        return b.build()

    @staticmethod
    def _build_structure_prompt(request: MultimodalRequest) -> str:
        return (
            "Detect and describe the table structure in this image. "
            "Identify: number of rows, number of columns, header rows, "
            "merged cells, and bounding coordinates if possible. "
            "Respond in JSON: {rows, columns, headers, merged_cells, cells}."
        )

    @staticmethod
    def _build_extraction_prompt(request: MultimodalRequest, structure: Dict) -> str:
        base = (
            "Extract all text values from the table in this image. "
            "Return: headers (list), rows (list of lists), in JSON format."
        )
        if structure:
            base += f" Hint: the table has approximately {structure.get('rows', '?')} rows."
        if request.text:
            base = request.text
        return base


# ── Graphic Detection Pipeline ────────────────────────────────────────────────

class GraphicDetectionPipeline(MultimodalPipeline):
    """
    Detect visual elements (charts, diagrams, figures) in images/pages.

    Requires: ModelCapability.GRAPHIC_DETECTION
    Note: Detection only — not semantic chart understanding.
    For chart reasoning, use a VISION + CHART_UNDERSTANDING capable model.
    """
    name                = "graphic"
    required_capability = ModelCapability.GRAPHIC_DETECTION

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "GraphicDetectionPipeline")
        t0 = time.perf_counter()

        result = self._mm_router.route(request, "graphic")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            # Fallback: try VISION as a weaker alternative
            fallback_req = MultimodalRequest.build(
                text                  = request.text,
                media                 = request.media if request.media else None,
                required_capabilities = frozenset({ModelCapability.VISION}),
                output_format         = request.output_format,
            )
            fallback = self._mm_router.route(fallback_req, "image")
            if not fallback.success:
                return self._routing_failure(request, result.reason or "no graphic detection model", routing_ms)
            result = fallback
            b.set_fallback("GRAPHIC_DETECTION model unavailable — using VISION model")

        prompt = (
            "Identify all visual graphic elements in this image: charts, diagrams, "
            "figures, plots, illustrations, and infographics. "
            "For each: type, location description, and what it represents. "
            "Respond in JSON: {elements: [{type, location, description}]}."
        )
        if request.text:
            prompt = request.text

        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        b.record_inference_latency((time.perf_counter() - t1) * 1000)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.75)
            try:
                b.set_structured(json.loads(response))
            except (json.JSONDecodeError, ValueError):
                b.set_structured({"raw": response})
        else:
            b.set_error("Graphic detection model produced no output.")
            b.set_fallback("No graphic elements detected.")

        return b.build()


# ── Audio Pipeline ────────────────────────────────────────────────────────────

class AudioPipeline(MultimodalPipeline):
    """
    Audio transcription (ASR).

    Requires: ModelCapability.SPEECH_TO_TEXT
    No permanent audio storage by default.
    """
    name                = "audio"
    required_capability = ModelCapability.SPEECH_TO_TEXT

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "AudioPipeline")
        t0 = time.perf_counter()

        result = self._mm_router.route(request, "audio")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            return self._routing_failure(request, result.reason or "no ASR model", routing_ms)

        prompt = (
            "Transcribe this audio recording. "
            "Provide: full transcript, language detected, confidence score. "
        )
        if request.output_format == "json":
            prompt += "Respond in JSON: {transcript, language, confidence, timestamps}."
        if request.text:
            prompt = request.text

        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        b.record_inference_latency((time.perf_counter() - t1) * 1000)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.88)
        else:
            b.set_error("ASR model produced no output.")
            b.set_fallback("No transcription from audio provider.")

        return b.build()


# ── Video Pipeline (stub) ─────────────────────────────────────────────────────

class VideoPipeline(MultimodalPipeline):
    """
    Video pipeline — INTERFACE STUB ONLY for Phase 14.

    Does NOT perform real video inference. No heavyweight dependencies added.
    Provides the interface contract for future implementation.

    Future implementation will:
      - Use VIDEO_UNDERSTANDING capable models via ModelRouter.
      - Extract frames via an optional frame sampler.
      - Extract audio track for ASR processing.
    """
    name                = "video"
    required_capability = ModelCapability.VIDEO_UNDERSTANDING

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        """Return metadata only — no inference in Phase 14 stub."""
        b = MultimodalResultBuilder(request.request_id, "VideoPipeline")
        media = request.media[0] if request.media else None

        if media is None:
            b.set_error("No video media provided.")
            return b.build()

        # Metadata extraction only
        import pathlib
        p = pathlib.Path(media.path)
        metadata = {
            "filename":   p.name,
            "size_bytes": media.size_bytes,
            "mime_type":  media.mime_type,
            "note":       "Video inference not yet implemented. Phase 15.",
        }
        b.set_structured(metadata)
        b.set_output_text(
            f"Video file: {p.name} ({media.size_bytes} bytes). "
            "Full video understanding will be available in a future phase."
        )
        b.set_fallback("VIDEO_UNDERSTANDING: Phase 14 stub — metadata only.")
        b.set_confidence(1.0)   # metadata extraction always succeeds
        b.set_success()
        return b.build()

    def sample_frames_interface(self) -> Dict[str, Any]:
        """Future frame sampling interface contract."""
        return {
            "status":      "not_implemented",
            "description": "Frame sampling interface — Phase 15.",
        }

    def extract_audio_interface(self) -> Dict[str, Any]:
        """Future audio extraction interface contract."""
        return {
            "status":      "not_implemented",
            "description": "Audio extraction from video — Phase 15.",
        }


# ── Voice Pipeline ────────────────────────────────────────────────────────────

class SpeechInput:
    """Interface for speech input handling."""
    def __init__(self, audio_path: str, language: Optional[str] = None) -> None:
        self.audio_path = audio_path
        self.language   = language

    def to_dict(self) -> Dict[str, Any]:
        return {"audio_path": self.audio_path, "language": self.language}


class SpeechOutput:
    """Interface for speech output handling."""
    def __init__(self, text: str, provider: Optional[str] = None) -> None:
        self.text     = text
        self.provider = provider

    def to_dict(self) -> Dict[str, Any]:
        return {"text": self.text, "provider": self.provider}


class VoiceCapabilities:
    """Voice capability status — provider-independent."""
    def __init__(
        self,
        asr_available:   bool,
        tts_available:   bool,
        full_duplex:     bool,
        providers:       List[str],
    ) -> None:
        self.asr_available  = asr_available
        self.tts_available  = tts_available
        self.full_duplex    = full_duplex
        self.providers      = providers

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asr_available":  self.asr_available,
            "tts_available":  self.tts_available,
            "full_duplex":    self.full_duplex,
            "providers":      self.providers,
        }


class VoicePipeline(MultimodalPipeline):
    """
    Voice pipeline: ASR + TTS.

    Requires: SPEECH_TO_TEXT (input) and/or TEXT_TO_SPEECH (output).
    Provider-independent — routing through ModelRouter.
    """
    name                = "voice"
    required_capability = ModelCapability.SPEECH_TO_TEXT

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        # Delegate to audio pipeline for transcription
        audio_pipeline = AudioPipeline(self._mm_router, self._provider_manager)
        return audio_pipeline.process(request)

    def get_capabilities(self) -> VoiceCapabilities:
        """Return voice capability status from ModelRouter perspective."""
        # Check if ASR and TTS models are available through routing
        asr_req = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.SPEECH_TO_TEXT}),
        )
        tts_req = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.TEXT_TO_SPEECH}),
        )
        asr_result = self._mm_router.route(asr_req, "audio")
        tts_result = self._mm_router.route(tts_req, "voice")

        providers: List[str] = []
        if asr_result.success and asr_result.provider:
            providers.append(asr_result.provider)
        if tts_result.success and tts_result.provider and tts_result.provider not in providers:
            providers.append(tts_result.provider)

        # Full-duplex: needs both in same model
        full_duplex_req = MultimodalRequest.build(
            required_capabilities=frozenset({
                ModelCapability.SPEECH_TO_TEXT,
                ModelCapability.TEXT_TO_SPEECH,
            }),
        )
        fd_result   = self._mm_router.route(full_duplex_req, "voice")

        return VoiceCapabilities(
            asr_available  = asr_result.success,
            tts_available  = tts_result.success,
            full_duplex    = fd_result.success,
            providers      = providers,
        )


# ── LipSync Pipeline (graceful degradation) ───────────────────────────────────

class LipSyncPipeline(MultimodalPipeline):
    """
    LipSync pipeline.

    If a LIPSYNC-capable model is registered and enabled in ModelRegistry:
      → routes and processes normally.

    If no LIPSYNC model is available:
      → returns UnsupportedCapabilityResult gracefully.
      → NEVER fails NEMO startup.
      → NEVER affects normal voice operation.
    """
    name                = "lipsync"
    required_capability = ModelCapability.LIPSYNC

    def process(self, request: MultimodalRequest) -> MultimodalResult:
        b = MultimodalResultBuilder(request.request_id, "LipSyncPipeline")
        t0 = time.perf_counter()

        result = self._mm_router.route(request, "lipsync")
        routing_ms = (time.perf_counter() - t0) * 1000
        b.record_routing_latency(routing_ms)

        if not result.success:
            # Graceful degradation — this is expected when no LipSync model is registered
            b.set_error(
                "LipSync is not available. No LIPSYNC-capable model is registered "
                "and enabled. NEMO continues operating normally."
            )
            b.set_fallback("No LIPSYNC model available — graceful degradation.")
            b.set_structured({
                "supported": False,
                "reason":    "No LIPSYNC-capable model registered and enabled.",
                "note":      "Register a LIPSYNC model to enable this capability.",
            })
            return b.build()

        # Model available — proceed
        prompt = request.text or "Generate lip-sync animation for the provided audio."

        t1 = time.perf_counter()
        media = request.media[0] if request.media else None
        response = self._call_provider(result.provider, result.model_id, prompt, media)
        b.record_inference_latency((time.perf_counter() - t1) * 1000)

        if response:
            b.set_output_text(response)
            b.set_model(result.model_id, result.provider)
            b.set_confidence(0.9)
            b.set_success()
        else:
            b.set_error("LipSync model produced no output.")
            b.set_fallback("LipSync provider returned empty response.")

        return b.build()


# ── Pipeline registry ─────────────────────────────────────────────────────────

def create_pipelines(
    mm_router:        MultimodalRouter,
    provider_manager: Optional["ProviderManager"] = None,
) -> Dict[str, MultimodalPipeline]:
    """
    Create all pipeline instances and return a name→pipeline dict.

    Adding a new pipeline: instantiate it and add to the returned dict.
    No other files need to change.
    """
    kwargs = dict(mm_router=mm_router, provider_manager=provider_manager)
    return {
        "image":         ImagePipeline(**kwargs),
        "ocr":           OCRPipeline(**kwargs),
        "layout":        DocumentLayoutPipeline(**kwargs),
        "table":         TablePipeline(**kwargs),
        "graphic":       GraphicDetectionPipeline(**kwargs),
        "audio":         AudioPipeline(**kwargs),
        "video":         VideoPipeline(**kwargs),
        "voice":         VoicePipeline(**kwargs),
        "lipsync":       LipSyncPipeline(**kwargs),
    }
