"""
core/multimodal/media.py
=========================
MediaType enum and MediaObject — immutable, validated media reference.

Design rules
------------
* MediaObject is a frozen dataclass — immutable after creation.
* No file content is stored — only path references + metadata.
* Construction validates through MediaValidator.
* No API keys, no provider fields.
* content_hash is computed lazily and stored immutably.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

from core.multimodal.validation import MediaValidator, ValidationResult
from core.multimodal.defaults   import EXTENSION_TO_MIME, media_type_from_mime


class MediaType(str, Enum):
    """Supported media categories."""
    IMAGE          = "image"
    DOCUMENT       = "document"
    AUDIO          = "audio"
    VIDEO          = "video"
    TABLE          = "table"           # tabular data file (CSV, XLSX, etc.)
    SCREEN_CAPTURE = "screen_capture"  # screenshot / screen recording

    @classmethod
    def from_mime(cls, mime: str) -> "MediaType":
        """Infer MediaType from a MIME string. Returns IMAGE as default fallback."""
        cat = media_type_from_mime(mime)
        _map = {
            "image":    cls.IMAGE,
            "document": cls.DOCUMENT,
            "audio":    cls.AUDIO,
            "video":    cls.VIDEO,
        }
        return _map.get(cat, cls.IMAGE)


class MediaValidationError(ValueError):
    """Raised when MediaObject construction fails validation."""


@dataclass(frozen=True)
class MediaObject:
    """
    Immutable reference to a validated media file.

    Attributes
    ----------
    media_id   : Unique identifier for this media object (UUID by default).
    media_type : Category (image, document, audio, video, table, screen_capture).
    path       : Canonical, resolved, validated local file path.
    mime_type  : Verified MIME type (from whitelist + extension consistency check).
    size_bytes : File size in bytes.
    content_hash : SHA-256 hex digest of file contents (optional — None if skipped).
    metadata   : Arbitrary read-only key/value pairs. MUST NOT contain secrets.
    """
    media_id:     str
    media_type:   MediaType
    path:         str
    mime_type:    str
    size_bytes:   int
    content_hash: Optional[str]        = None
    metadata:     Dict[str, Any]       = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Ensure metadata is a shallow copy (frozen dataclass can't do this in field)
        object.__setattr__(self, "metadata", dict(self.metadata))

    @classmethod
    def create(
        cls,
        path:            str,
        media_type:      Optional[MediaType] = None,
        mime_type:       Optional[str]       = None,
        compute_hash:    bool                = False,
        media_id:        Optional[str]       = None,
        metadata:        Optional[Dict[str, Any]] = None,
        max_size_bytes:  Optional[int]       = None,
    ) -> "MediaObject":
        """
        Validate and construct a MediaObject.

        Raises
        ------
        MediaValidationError
            If path fails any security or format check.
        """
        result: ValidationResult = MediaValidator.validate(
            path           = path,
            mime_type      = mime_type,
            max_size_bytes = max_size_bytes,
        )
        if not result.valid:
            raise MediaValidationError(
                f"Media validation failed for {path!r}: "
                + "; ".join(result.errors)
            )

        canonical = result.canonical_path  # type: ignore[assignment]
        resolved_mime = result.resolved_mime or (mime_type or "application/octet-stream")

        # Infer media type if not given
        if media_type is None:
            media_type = MediaType.from_mime(resolved_mime)

        # File size
        import pathlib
        size_bytes = pathlib.Path(canonical).stat().st_size

        # Optional hash
        content_hash: Optional[str] = None
        if compute_hash:
            content_hash = MediaValidator.content_hash(canonical)

        return cls(
            media_id     = media_id or str(uuid.uuid4()),
            media_type   = media_type,
            path         = canonical,
            mime_type    = resolved_mime,
            size_bytes   = size_bytes,
            content_hash = content_hash,
            metadata     = metadata or {},
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict. Never includes secrets."""
        return {
            "media_id":     self.media_id,
            "media_type":   self.media_type.value,
            "path":         self.path,
            "mime_type":    self.mime_type,
            "size_bytes":   self.size_bytes,
            "content_hash": self.content_hash,
            "metadata":     dict(self.metadata),
        }

    def __repr__(self) -> str:
        import pathlib
        name = pathlib.Path(self.path).name
        return (
            f"<MediaObject id={self.media_id[:8]}... "
            f"type={self.media_type.value} "
            f"file={name!r} "
            f"size={self.size_bytes}B>"
        )
