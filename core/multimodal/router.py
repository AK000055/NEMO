"""
core/multimodal/router.py
==========================
MultimodalRouter — thin translation/coordination adapter over ModelRouter.

Architecture
------------
    MultimodalRequest
         ↓
    MultimodalRouter.route()
         ↓  (translates to ModelRoutingRequest)
    ModelRouter.route()          ← the ONLY model selection authority
         ↓
    ModelRoutingResult

Design invariants
-----------------
* MultimodalRouter NEVER scores models independently.
* MultimodalRouter NEVER maintains a routing policy.
* MultimodalRouter NEVER chooses a provider directly.
* MultimodalRouter NEVER overrides hard filters from ModelRouter.
* User preference signals are injected as soft advisory hints ONLY —
  they cannot override hard constraints.
* route() NEVER RAISES — returns a failure ModelRoutingResult on error.
* Experimental models are allowed when no stable alternative exists
  (allow_experimental=True passed to ModelRoutingRequest).
"""
from __future__ import annotations

import logging
import time
from typing import Any, FrozenSet, Optional, TYPE_CHECKING

from core.models.capabilities       import ModelCapability
from core.model_routing.request     import ModelRoutingRequest
from core.model_routing.result      import ModelRoutingResult
from core.multimodal.request        import MultimodalRequest
from core.multimodal.capabilities   import get_required_capabilities

if TYPE_CHECKING:
    from core.model_routing.router  import ModelRouter
    from core.user_intelligence      import LearningEngine

_log = logging.getLogger("orbit.multimodal.router")


class MultimodalRouter:
    """
    Coordination adapter that translates MultimodalRequests into
    ModelRoutingRequests and delegates all model selection to ModelRouter.

    Parameters
    ----------
    model_router : ModelRouter
        The authoritative model router. Never replaced or bypassed.
    user_intelligence : LearningEngine, optional
        Used to extract advisory preference signals only.
    verbose : bool
        Enable debug logging.
    """

    def __init__(
        self,
        model_router:      "ModelRouter",
        user_intelligence: Optional["LearningEngine"] = None,
        verbose:           bool                       = False,
    ) -> None:
        self._router  = model_router
        self._ui      = user_intelligence
        self._verbose = verbose

    def route(
        self,
        request:        MultimodalRequest,
        pipeline_name:  str,
        allow_experimental: bool = True,
    ) -> ModelRoutingResult:
        """
        Route a MultimodalRequest through the ModelRouter.

        This method:
        1. Translates required_capabilities from MultimodalRequest.
        2. Extracts advisory preference signals from UserIntelligence.
        3. Builds a ModelRoutingRequest.
        4. Calls ModelRouter.route() — the ONLY selection authority.
        5. Returns the ModelRoutingResult unchanged.

        Never raises. Returns failure result on any internal error.
        """
        t0 = time.perf_counter()
        try:
            return self._route_impl(request, pipeline_name, allow_experimental)
        except Exception as exc:
            elapsed = (time.perf_counter() - t0) * 1000
            _log.error("[MMROUTER] Unexpected error: %s", exc)
            return ModelRoutingResult.failure(
                reason            = f"MultimodalRouter internal error: {type(exc).__name__}: {exc}",
                request_id        = request.request_id,
                routing_latency_s = elapsed / 1000,
                policy_name       = "multimodal",
            )

    def _route_impl(
        self,
        request:            MultimodalRequest,
        pipeline_name:      str,
        allow_experimental: bool,
    ) -> ModelRoutingResult:
        # ── Step 1: Build required capability set ─────────────────────────────
        # Start from the pipeline's base requirements
        pipeline_caps = get_required_capabilities(pipeline_name)
        # Merge with any explicit capabilities from the request
        all_caps: FrozenSet[ModelCapability] = pipeline_caps | request.required_capabilities

        # ── Step 2: Advisory preference signals from UserIntelligence ─────────
        preferred_providers: tuple = ()
        preferred_models:    tuple = ()
        if self._ui is not None:
            try:
                # Extract the first-task-category signal for the pipeline
                sig = self._ui.get_model_signal(pipeline_name)
                if sig is not None and sig.confidence >= 0.3:
                    # Inject as SOFT preference — ModelRouter may override
                    if sig.preferred_provider:
                        preferred_providers = (sig.preferred_provider,)
                    if sig.preferred_model:
                        preferred_models = (sig.preferred_model,)
                    if self._verbose:
                        _log.debug(
                            "[MMROUTER] User preference signal for %r: "
                            "provider=%r model=%r confidence=%.2f",
                            pipeline_name,
                            sig.preferred_provider,
                            sig.preferred_model,
                            sig.confidence,
                        )
            except Exception as exc:
                # Advisory only — never fail routing because of UI errors
                _log.debug("[MMROUTER] UserIntelligence signal error (ignored): %s", exc)

        # ── Step 3: Required input modalities ─────────────────────────────────
        required_modalities: FrozenSet[str] = frozenset()
        if request.media:
            required_modalities = frozenset(m.media_type.value for m in request.media)

        # ── Step 4: Build ModelRoutingRequest ─────────────────────────────────
        routing_request = ModelRoutingRequest(
            request_id             = request.request_id,
            required_capabilities  = all_caps,
            required_modalities    = required_modalities,
            preferred_providers    = preferred_providers,
            preferred_models       = preferred_models,
            allow_experimental     = allow_experimental,
            latency_preference     = float(request.constraints.get("latency_preference", 0.5)),
            quality_preference     = float(request.constraints.get("quality_preference", 0.5)),
            metadata               = {"pipeline": pipeline_name, "source": "multimodal"},
        )

        if self._verbose:
            _log.debug(
                "[MMROUTER] Routing pipeline=%r caps=%s",
                pipeline_name,
                [c.name for c in all_caps],
            )

        # ── Step 5: Delegate to ModelRouter (the sole authority) ──────────────
        return self._router.route(routing_request)
