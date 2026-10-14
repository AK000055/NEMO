"""
core/external_api/risk_classifier.py
======================================
NEMO Phase 22C -- Risk Classification Layer: Operation-Level Side-Effect Classifier

Classifies API operations according to their potential side-effects and risk profile.
Enforces the strict rule that HTTP method alone is NEVER authoritative for READ_ONLY.

Side-Effect Classes:
  - READ_ONLY         : Confirmed read, no persistent state change.
  - LOW_IMPACT_WRITE  : Minor write (e.g. cache clear, touch, ping, metrics).
  - WRITE             : Creates or modifies persistent state.
  - DESTRUCTIVE       : Deletes or overwrites irreversibly.
  - UNKNOWN           : Side-effect cannot be determined with confidence.

Evidence Precedence (highest wins):
  1. Explicit x-side-effect contract extension (highest trust, authoritative)
  2. Operation description/summary semantic keywords (overrides HTTP method)
  3. HTTP method (LOWEST trust -- never sole basis for READ_ONLY)

Key Invariants:
  - HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS = True
  - UNKNOWN_MUST_NEVER_SILENTLY_BECOME_READ_ONLY = True
  - API_DISCOVERY_NEVER_EXECUTES = True
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple

from core.external_api.contract_models import ApiOperation

log = logging.getLogger("orbit.external_api.risk_classifier")


# =============================================================================
# Invariant constants
# =============================================================================

HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS: bool = True
UNKNOWN_MUST_NEVER_SILENTLY_BECOME_READ_ONLY: bool = True
API_DISCOVERY_NEVER_EXECUTES: bool = True
VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION: bool = True


# =============================================================================
# Side-Effect Class Enum
# =============================================================================

class SideEffectClass(str, Enum):
    """Side-effect classification of an API operation."""

    READ_ONLY        = "read_only"
    LOW_IMPACT_WRITE = "low_impact_write"
    WRITE            = "write"
    DESTRUCTIVE      = "destructive"
    UNKNOWN          = "unknown"


# =============================================================================
# Classification Result
# =============================================================================

@dataclass
class ClassificationResult:
    """
    Result of operation side-effect classification.

    Fields
    ------
    side_effect : SideEffectClass
        Determined side-effect category.
    confidence : float
        Confidence level between 0.0 and 1.0.
    evidence : List[str]
        List of evidence strings that influenced the decision.
    explanation : str
        Human-readable summary of the rationale.
    is_authoritative : bool
        True ONLY if an explicit contract extension (e.g. x-side-effect)
        was found and used.
    """

    side_effect: SideEffectClass
    confidence: float
    evidence: List[str] = field(default_factory=list)
    explanation: str = ""
    is_authoritative: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "side_effect": self.side_effect.value,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "explanation": self.explanation,
            "is_authoritative": self.is_authoritative,
        }

    def __repr__(self) -> str:
        return (
            f"<ClassificationResult side_effect={self.side_effect.value} "
            f"confidence={self.confidence:.2f} authoritative={self.is_authoritative}>"
        )


# =============================================================================
# Semantic Keyword Sets
# =============================================================================

_DESTRUCTIVE_KEYWORDS: Set[str] = {
    "delete", "destroy", "remove", "purge", "erase", "drop",
    "terminate", "wipe", "cancel", "revoke", "unlink", "prune",
    "truncate", "expunge", "discard", "deprovision", "deactivate",
    "uninstall", "kill", "abort",
}

_LOW_IMPACT_PHRASES: List[Tuple[str, str]] = [
    ("clear", "cache"),
    ("cache", "clear"),
    ("flush", "cache"),
    ("invalidate", "cache"),
    ("refresh", "token"),
    ("view", "count"),
    ("increment", "counter"),
    ("sync", "clock"),
    ("audit", "log"),
]

_LOW_IMPACT_SINGLE_TOKENS: Set[str] = {
    "ping", "heartbeat", "touch",
}

_WRITE_KEYWORDS: Set[str] = {
    "create", "add", "insert", "update", "modify", "patch",
    "upload", "submit", "send", "save", "register", "apply",
    "reset", "set", "enable", "disable", "start", "stop",
    "restart", "post", "put", "append", "import", "publish",
    "transfer", "execute", "trigger", "run", "process", "generate",
    "assign", "attach", "bind", "lock", "unlock", "configure",
}

_READ_ONLY_KEYWORDS: Set[str] = {
    "get", "fetch", "list", "search", "find", "read", "query",
    "check", "describe", "inspect", "view", "export", "download",
    "lookup", "retrieve", "count", "show", "details", "status",
    "info", "browse", "peek", "verify", "validate", "scan", "poll",
}


# =============================================================================
# Classifier Implementation
# =============================================================================

class OperationSideEffectClassifier:
    """
    Operation-level side-effect classifier for API operations.

    Enforces 3-tier evidence precedence:
      Tier 1: Explicit x-side-effect extension (authoritative, confidence=1.0)
      Tier 2: Semantic keywords in summary, description, path, operation_id
      Tier 3: HTTP method fallback (LOWEST trust; never sole basis for READ_ONLY)
    """

    def classify(self, operation: ApiOperation) -> ClassificationResult:
        """
        Classify the side-effect of an ApiOperation.

        Parameters
        ----------
        operation : ApiOperation
            The operation to classify.

        Returns
        -------
        ClassificationResult
        """
        # Tier 1: Check explicit contract extension (highest trust)
        extension_result = self._check_explicit_extension(operation)
        if extension_result is not None:
            return extension_result

        # Tier 2: Check semantic keywords across operation metadata
        semantic_result = self._check_semantics(operation)
        if semantic_result is not None:
            return semantic_result

        # Tier 3: HTTP method fallback (lowest trust)
        return self._check_http_method_fallback(operation)

    # -------------------------------------------------------------------------
    # Tier 1: Explicit contract extension
    # -------------------------------------------------------------------------

    def _check_explicit_extension(
        self,
        operation: ApiOperation,
    ) -> Optional[ClassificationResult]:
        """Check for explicit x-side-effect extension in provenance or attributes."""
        ext_value: Optional[str] = None

        # Check provenance dict
        if isinstance(operation.provenance, dict):
            ext_value = operation.provenance.get("x-side-effect") or operation.provenance.get("x_side_effect")
            if not ext_value and "extensions" in operation.provenance:
                exts = operation.provenance.get("extensions")
                if isinstance(exts, dict):
                    ext_value = exts.get("x-side-effect") or exts.get("x_side_effect")

        # Check direct attribute if attached dynamically
        if not ext_value:
            ext_value = getattr(operation, "x_side_effect", None) or getattr(operation, "side_effect", None)

        if not ext_value or not isinstance(ext_value, str):
            return None

        # Normalize extension string
        norm_val = ext_value.strip().lower().replace("-", "_")

        matched_class: Optional[SideEffectClass] = None
        for sec in SideEffectClass:
            if sec.value == norm_val:
                matched_class = sec
                break

        if matched_class is None:
            log.warning(
                "[RISK_CLASSIFIER] Unknown x-side-effect value %r on %s %s",
                ext_value, operation.method, operation.path,
            )
            return ClassificationResult(
                side_effect=SideEffectClass.UNKNOWN,
                confidence=0.5,
                evidence=[f"Unrecognised x-side-effect extension value: '{ext_value}'"],
                explanation=f"Operation declares unrecognized x-side-effect extension '{ext_value}'.",
                is_authoritative=True,
            )

        return ClassificationResult(
            side_effect=matched_class,
            confidence=1.0,
            evidence=[f"Explicit x-side-effect contract extension: '{matched_class.value}'"],
            explanation=f"Authoritative classification from contract extension: {matched_class.value}.",
            is_authoritative=True,
        )

    # -------------------------------------------------------------------------
    # Tier 2: Semantic keywords
    # -------------------------------------------------------------------------

    def _check_semantics(
        self,
        operation: ApiOperation,
    ) -> Optional[ClassificationResult]:
        """Extract tokens from summary, description, operation_id, path, and tags."""
        text_corpus = " ".join([
            operation.summary or "",
            operation.description or "",
            operation.operation_id or "",
            operation.path or "",
            " ".join(operation.tags or []),
        ])

        # CamelCase word separation: "deleteUser" -> "delete User"
        separated = re.sub(r"([a-z])([A-Z])", r"\1 \2", text_corpus)
        # Slashes and punctuation replaced with space
        clean_text = re.sub(r"[^a-zA-Z0-9]+", " ", separated).lower()

        raw_tokens = set(clean_text.split())

        # Include basic stemming to capture plural and past/present verb forms
        tokens: Set[str] = set(raw_tokens)
        for t in raw_tokens:
            if t.endswith("ing") and len(t) > 5:
                tokens.add(t[:-3])
            elif t.endswith("ed") and len(t) > 4:
                tokens.add(t[:-2])
                tokens.add(t[:-1])
            elif t.endswith("es") and len(t) > 4:
                tokens.add(t[:-2])
                tokens.add(t[:-1])
            elif t.endswith("s") and len(t) > 3:
                tokens.add(t[:-1])

        # Low-impact phrases check
        low_impact_matches: List[str] = []
        for w1, w2 in _LOW_IMPACT_PHRASES:
            if (w1 in tokens and w2 in tokens) or f"{w1}_{w2}" in raw_tokens or f"{w1}{w2}" in raw_tokens:
                low_impact_matches.append(f"{w1} {w2}")
        for st in _LOW_IMPACT_SINGLE_TOKENS:
            if st in tokens:
                low_impact_matches.append(st)

        # Check keyword sets with priority: DESTRUCTIVE > LOW_IMPACT > WRITE > READ_ONLY
        destructive_matches = tokens.intersection(_DESTRUCTIVE_KEYWORDS)
        write_matches = tokens.intersection(_WRITE_KEYWORDS)
        read_matches = tokens.intersection(_READ_ONLY_KEYWORDS)

        # Destructive takes top precedence in semantic analysis
        if destructive_matches:
            evidence = [f"Semantic destructive keyword(s) detected: {sorted(destructive_matches)}"]
            path_op_raw = re.sub(r"([a-z])([A-Z])", r"\1 \2", (operation.path + " " + operation.operation_id))
            path_op_tokens = set(re.sub(r"[^a-zA-Z0-9]+", " ", path_op_raw).lower().split())
            conf = 0.95 if path_op_tokens.intersection(_DESTRUCTIVE_KEYWORDS) else 0.88
            return ClassificationResult(
                side_effect=SideEffectClass.DESTRUCTIVE,
                confidence=conf,
                evidence=evidence,
                explanation=f"Semantic evidence indicates destructive operation: {', '.join(sorted(destructive_matches))}.",
                is_authoritative=False,
            )

        # Low-impact write phrases (e.g. cache clear)
        if low_impact_matches:
            evidence = [f"Semantic low-impact write keyword(s) detected: {sorted(low_impact_matches)}"]
            return ClassificationResult(
                side_effect=SideEffectClass.LOW_IMPACT_WRITE,
                confidence=0.85,
                evidence=evidence,
                explanation=f"Semantic evidence indicates low-impact write operation: {', '.join(sorted(low_impact_matches))}.",
                is_authoritative=False,
            )

        # Standard write keywords
        if write_matches and not (read_matches and operation.method.lower() == "get" and not write_matches.intersection(tokens)):
            evidence = [f"Semantic write keyword(s) detected: {sorted(write_matches)}"]
            conf = 0.90 if operation.method.lower() in ("post", "put", "patch") else 0.80
            return ClassificationResult(
                side_effect=SideEffectClass.WRITE,
                confidence=conf,
                evidence=evidence,
                explanation=f"Semantic evidence indicates state modification: {', '.join(sorted(write_matches))}.",
                is_authoritative=False,
            )

        # Read-only keywords
        if read_matches:
            evidence = [f"Semantic read keyword(s) detected: {sorted(read_matches)}"]
            # If method is POST (e.g. POST /search), read keywords still classify as READ_ONLY
            conf = 0.90 if operation.method.lower() in ("get", "head", "options") else 0.80
            return ClassificationResult(
                side_effect=SideEffectClass.READ_ONLY,
                confidence=conf,
                evidence=evidence,
                explanation=f"Semantic evidence indicates read-only operation: {', '.join(sorted(read_matches))}.",
                is_authoritative=False,
            )

        return None

    # -------------------------------------------------------------------------
    # Tier 3: HTTP method fallback
    # -------------------------------------------------------------------------

    def _check_http_method_fallback(
        self,
        operation: ApiOperation,
    ) -> ClassificationResult:
        """
        Fallback classification based on HTTP method.

        CRITICAL:
        HTTP method is LOWEST trust and is NEVER the sole basis for READ_ONLY.
        UNKNOWN must NEVER silently become READ_ONLY.
        """
        method = (operation.method or "").lower().strip()

        if method == "delete":
            return ClassificationResult(
                side_effect=SideEffectClass.DESTRUCTIVE,
                confidence=0.65,
                evidence=["HTTP method DELETE (unverified by description)"],
                explanation="HTTP DELETE method suggests destructive behavior, but lacks semantic confirmation.",
                is_authoritative=False,
            )

        if method in ("post", "put", "patch"):
            return ClassificationResult(
                side_effect=SideEffectClass.WRITE,
                confidence=0.60,
                evidence=[f"HTTP method {method.upper()} (unverified by description)"],
                explanation=f"HTTP {method.upper()} method suggests write behavior, but lacks semantic confirmation.",
                is_authoritative=False,
            )

        # For GET, HEAD, OPTIONS or any other method without semantic evidence:
        # HTTP method alone is NEVER sufficient to declare READ_ONLY.
        # Fall back conservatively to UNKNOWN.
        return ClassificationResult(
            side_effect=SideEffectClass.UNKNOWN,
            confidence=0.30,
            evidence=[
                f"HTTP method {method.upper()} without confirming semantic keywords cannot establish read-only status"
            ],
            explanation=(
                f"Operation method '{method.upper()}' lacks semantic or extension evidence. "
                "Per security policy, HTTP method alone cannot establish READ_ONLY; classified as UNKNOWN."
            ),
            is_authoritative=False,
        )
