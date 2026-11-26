"""
core/request_normalizer.py
==========================
NEMO Phase 26A — Controller Decomposition: Request Normalizer.

Extracts entry-point request validation, text normalization, and trust-tier
tagging from AgentController into a focused, low-coupling module.

Responsibilities:
  1. Entry-point validation: metadata type-checking, empty-text guards, request_id sanity.
  2. Text normalization: stripping whitespace, removing dangerous control characters.
  3. Trust-tier classification: tagging requests into Tier A (Built-in),
     Tier B (Dev-authorized), or Tier C (Untrusted/Third-party).
  4. Token pre-validation: detecting malformed dev_task_tokens before dispatch.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("nemo.request_normalizer")

# Regex to strip non-printable ASCII control characters (keep \t, \n, \r)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class TrustTier(str, Enum):
    """
    Trust classification for incoming requests and execution paths.

    TIER_A: First-party built-in operations (application code, respects confirmations).
    TIER_B: Explicitly authorized development tasks (requires valid LiveAuthHandle).
    TIER_C: Untrusted external / third-party / unverified inputs (fail closed).
    """
    TIER_A = "tier_a_builtin"
    TIER_B = "tier_b_dev"
    TIER_C = "tier_c_untrusted"


@dataclass
class NormalizedRequest:
    """
    Validated and normalized representation of an incoming request.

    Attributes:
        raw_text: Original input text before normalization.
        normalized_text: Cleaned, whitespace-collapsed, control-character-free text.
        request_id: Validated or newly assigned UUID4 string.
        source: Request source channel (e.g. "cli", "api", "voice", "untrusted").
        metadata: Validated dictionary metadata (guaranteed to be a dict).
        trust_tier: Classified TrustTier.
        is_dev_request: True if dev token is present or dev authorization needed.
        dev_token: Extracted dev token string, or None.
        token_is_malformed: True if a token key was present but invalid.
        malformed_reason: Explanation if token or request is malformed.
    """
    raw_text: str
    normalized_text: str
    request_id: str
    source: str = "cli"
    metadata: Dict[str, Any] = field(default_factory=dict)
    trust_tier: TrustTier = TrustTier.TIER_A
    is_dev_request: bool = False
    dev_token: Optional[str] = None
    token_is_malformed: bool = False
    malformed_reason: str = ""
    voice: bool = False
    attachments: List[Any] = field(default_factory=list)


class RequestNormalizer:
    """
    Validates, normalizes, and classifies requests entering NEMO's controller.
    """

    _ABSENT = object()

    def __init__(self, default_source: str = "cli") -> None:
        self.default_source = default_source

    def normalize_text(self, text: str) -> str:
        """
        Normalize raw user text:
          - Strip leading/trailing whitespace
          - Remove dangerous non-printable ASCII control characters
          - Collapse excessive internal whitespace
        """
        if not text:
            return ""
        # Remove control characters
        cleaned = _CONTROL_CHAR_RE.sub("", text)
        # Collapse multiple whitespace characters to single spaces
        cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
        return cleaned

    def validate_request_id(self, request_id: Any) -> str:
        """
        Validate that request_id is a valid UUID string.
        If missing or invalid, generates a fresh UUID4.
        """
        if isinstance(request_id, str) and request_id.strip():
            try:
                uuid_obj = uuid.UUID(request_id.strip())
                return str(uuid_obj)
            except (ValueError, AttributeError):
                pass
        return str(uuid.uuid4())

    def validate_and_normalize(
        self,
        request: Any,
    ) -> Tuple[bool, Optional[NormalizedRequest], str]:
        """
        Full validation and normalization pass on an incoming request object.

        Returns:
            (valid: bool, normalized: Optional[NormalizedRequest], error_message: str)
        """
        if request is None:
            return False, None, "Request is None."

        # 1. Metadata dictionary guard (DEV-1.4 C-1 requirement)
        raw_meta = getattr(request, "metadata", None)
        if not isinstance(raw_meta, dict):
            type_name = type(raw_meta).__name__ if raw_meta is not None else "None"
            return False, None, f"Request denied: metadata must be a dictionary (got {type_name})."

        metadata = dict(raw_meta)

        # 2. Text validation
        raw_text = getattr(request, "text", "")
        if not isinstance(raw_text, str) or not raw_text.strip():
            return False, None, "Empty request - nothing to do."

        normalized_text = self.normalize_text(raw_text)
        if not normalized_text:
            return False, None, "Empty request after normalization."

        # 3. Request ID validation
        raw_id = getattr(request, "request_id", None)
        validated_id = self.validate_request_id(raw_id)

        # 4. Source and flags
        source = getattr(request, "source", self.default_source) or self.default_source
        voice = bool(getattr(request, "voice", False))
        attachments = list(getattr(request, "attachments", []))

        # 5. Token classification (unambiguous sentinel logic matching DEV-1.4)
        raw_token = metadata.get("dev_task_token", self._ABSENT)
        token_present = raw_token is not self._ABSENT
        token_is_malformed = False
        malformed_reason = ""
        dev_token: Optional[str] = None

        if token_present:
            if not (isinstance(raw_token, str) and raw_token.strip()):
                token_is_malformed = True
                malformed_reason = (
                    f"Malformed dev_task_token (type={type(raw_token).__name__}). "
                    "Token must be a non-empty, non-whitespace string."
                )
            else:
                dev_token = raw_token.strip()

        # 6. Trust Tier Determination
        # Untrusted channels
        if source in ("untrusted", "external_api_untrusted", "third_party"):
            trust_tier = TrustTier.TIER_C
        elif token_present and not token_is_malformed:
            trust_tier = TrustTier.TIER_B
        else:
            trust_tier = TrustTier.TIER_A

        normalized = NormalizedRequest(
            raw_text=raw_text,
            normalized_text=normalized_text,
            request_id=validated_id,
            source=source,
            metadata=metadata,
            trust_tier=trust_tier,
            is_dev_request=token_present,
            dev_token=dev_token,
            token_is_malformed=token_is_malformed,
            malformed_reason=malformed_reason,
            voice=voice,
            attachments=attachments,
        )

        return True, normalized, ""
