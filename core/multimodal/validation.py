"""
core/multimodal/validation.py
==============================
MediaValidator — centralized security validation for all media inputs.

Design rules
------------
* ALL media security checks live here — not in individual pipelines.
* Never loads file content — only inspects path + metadata.
* Never fetches URLs — local paths only in Phase 14.
* Symlinks are resolved to canonical paths before any check.
* Returns ValidationResult, never raises on invalid input.
  Callers check result.valid before proceeding.
* Thread-safe (stateless — all methods are pure functions).
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import re
from dataclasses import dataclass, field
from typing import List, Optional

from core.multimodal.defaults import (
    ALLOWED_MIMES_BY_TYPE,
    ALL_ALLOWED_MIMES,
    BLOCKED_PATH_PREFIXES,
    EXTENSION_TO_MIME,
    MAX_IMAGE_SIZE_MB,
    MAX_DOCUMENT_SIZE_MB,
    MAX_AUDIO_SIZE_MB,
    MAX_VIDEO_SIZE_MB,
    MAX_GENERIC_SIZE_MB,
    media_type_from_mime,
)

_MB = 1024 * 1024

_SIZE_LIMITS: dict = {
    "image":    MAX_IMAGE_SIZE_MB    * _MB,
    "document": MAX_DOCUMENT_SIZE_MB * _MB,
    "audio":    MAX_AUDIO_SIZE_MB    * _MB,
    "video":    MAX_VIDEO_SIZE_MB    * _MB,
}

# Reject paths containing these traversal patterns
_TRAVERSAL_RE = re.compile(r"\.\.[/\\]|[/\\]\.\.")


@dataclass
class ValidationResult:
    """Result of a media validation check."""
    valid:          bool
    errors:         List[str]  = field(default_factory=list)
    canonical_path: Optional[str] = None
    resolved_mime:  Optional[str] = None

    def add_error(self, msg: str) -> None:
        self.valid = False
        self.errors.append(msg)

    @classmethod
    def ok(cls, canonical_path: str, resolved_mime: str) -> "ValidationResult":
        return cls(valid=True, canonical_path=canonical_path, resolved_mime=resolved_mime)

    @classmethod
    def fail(cls, *errors: str) -> "ValidationResult":
        return cls(valid=False, errors=list(errors))


class MediaValidator:
    """
    Stateless media security validator.

    All checks are deterministic and require no I/O beyond pathlib stat.
    No content is loaded. No URLs are accepted.
    """

    # ── Public API ────────────────────────────────────────────────────────────

    @staticmethod
    def validate(
        path:      str,
        mime_type: Optional[str] = None,
        max_size_bytes: Optional[int] = None,
    ) -> ValidationResult:
        """
        Validate a media file path.

        Checks (in order):
          1. Empty / None path
          2. Path traversal patterns
          3. URL rejection (Phase 14: local only)
          4. Canonical path resolution (resolves symlinks)
          5. Blocked directory prefixes
          6. File existence
          7. Is a file (not directory)
          8. MIME type (whitelist + extension consistency)
          9. File size limit
        """
        result = ValidationResult(valid=True)

        # 1. Empty path
        if not path or not str(path).strip():
            return ValidationResult.fail("Path must not be empty.")

        path_str = str(path).strip()

        # 2. URL rejection
        if path_str.startswith(("http://", "https://", "ftp://", "s3://", "//")):
            return ValidationResult.fail(
                "URL paths are not supported in Phase 14. "
                "Provide a local file path."
            )

        # 3. Path traversal
        if _TRAVERSAL_RE.search(path_str):
            return ValidationResult.fail(
                f"Path traversal detected in: {path_str!r}"
            )

        # 4. Resolve symlinks to canonical path
        try:
            p = pathlib.Path(path_str).resolve()
            canonical = str(p)
        except (OSError, ValueError) as exc:
            return ValidationResult.fail(f"Path resolution failed: {exc}")

        # 5. Blocked directory prefix
        canonical_lower = canonical.lower().replace("\\", "/")
        for blocked in BLOCKED_PATH_PREFIXES:
            norm_blocked = blocked.lower().replace("\\", "/")
            if canonical_lower.startswith(norm_blocked):
                return ValidationResult.fail(
                    f"Access denied: path is within a restricted directory "
                    f"({blocked!r})."
                )

        # 6. File existence
        if not p.exists():
            return ValidationResult.fail(f"File does not exist: {canonical!r}")

        # 7. Must be a regular file
        if not p.is_file():
            return ValidationResult.fail(f"Path is not a regular file: {canonical!r}")

        # 8. MIME type validation
        resolved_mime = MediaValidator._resolve_mime(canonical, mime_type, result)

        # 9. File size
        MediaValidator._check_size(p, resolved_mime, max_size_bytes, result)

        if result.valid:
            result.canonical_path = canonical
            result.resolved_mime  = resolved_mime
        return result

    @staticmethod
    def content_hash(path: str) -> Optional[str]:
        """Return SHA-256 hex digest of file contents, or None on error."""
        try:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return None

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _resolve_mime(
        canonical: str,
        claimed_mime: Optional[str],
        result: ValidationResult,
    ) -> Optional[str]:
        """
        Resolve and validate MIME type.

        If claimed_mime is provided: check it is whitelisted and matches extension.
        If not provided: derive from extension.
        Returns the resolved MIME string (may be None if extension unknown).
        """
        ext = pathlib.Path(canonical).suffix.lower()
        ext_mime = EXTENSION_TO_MIME.get(ext)

        if claimed_mime:
            # Normalize
            claimed_lower = claimed_mime.lower().split(";")[0].strip()
            # Whitelist check
            if claimed_lower not in ALL_ALLOWED_MIMES:
                result.add_error(
                    f"MIME type {claimed_mime!r} is not in the allowed list. "
                    "Unsupported media type."
                )
                return claimed_lower
            # Extension consistency (MIME spoofing detection)
            if ext_mime and claimed_lower != ext_mime:
                # Allow image/jpg ↔ image/jpeg aliasing
                if not (
                    {claimed_lower, ext_mime} <= {"image/jpeg", "image/jpg"}
                ):
                    result.add_error(
                        f"MIME type {claimed_mime!r} does not match file extension "
                        f"{ext!r} (expected {ext_mime!r}). Possible MIME spoofing."
                    )
            return claimed_lower
        else:
            # Derive from extension
            if ext_mime:
                if ext_mime not in ALL_ALLOWED_MIMES:
                    result.add_error(
                        f"File extension {ext!r} maps to unsupported MIME {ext_mime!r}."
                    )
                return ext_mime
            else:
                result.add_error(
                    f"Unknown file extension {ext!r}. Cannot determine MIME type. "
                    "Provide an explicit mime_type."
                )
                return None

    @staticmethod
    def _check_size(
        p: pathlib.Path,
        resolved_mime: Optional[str],
        max_size_bytes: Optional[int],
        result: ValidationResult,
    ) -> None:
        """Check file size against the applicable limit."""
        try:
            size = p.stat().st_size
        except OSError:
            result.add_error("Could not read file size.")
            return

        # Determine limit
        if max_size_bytes is not None:
            limit = max_size_bytes
        else:
            media_cat = media_type_from_mime(resolved_mime or "") if resolved_mime else "unknown"
            limit = _SIZE_LIMITS.get(media_cat, MAX_GENERIC_SIZE_MB * _MB)

        if size > limit:
            limit_mb = limit / _MB
            size_mb  = size  / _MB
            result.add_error(
                f"File size {size_mb:.1f} MB exceeds the limit of "
                f"{limit_mb:.1f} MB for this media type."
            )
