"""
core/multimodal/defaults.py
============================
Phase 14 multimodal constants, security limits, and capability maps.

Design rules
------------
* No API keys, no secrets, no provider-specific routing here.
* Security limits are conservative — they can be relaxed by configuration,
  never tightened by individual pipelines overriding this file.
* MIME whitelist is the single source of truth for accepted media types.
  Do NOT spread MIME checks across pipeline files.
* Access-type metadata is informational — runtime eligibility must come
  from ProviderManager health, not from this file.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Set

# ── Package identity ──────────────────────────────────────────────────────────

MULTIMODAL_VERSION = "1.0.0"

# ── File-size security limits ─────────────────────────────────────────────────

MAX_IMAGE_SIZE_MB    = 20      # Maximum image file size
MAX_DOCUMENT_SIZE_MB = 100     # Maximum document file size
MAX_AUDIO_SIZE_MB    = 500     # Maximum audio file size
MAX_VIDEO_SIZE_MB    = 2048    # Maximum video file size (stub only)
MAX_GENERIC_SIZE_MB  = 100     # Default for any unrecognised media type

# ── Temporary media lifetime ──────────────────────────────────────────────────

TEMP_MEDIA_LIFETIME_S = 3600   # Default: 1 hour. No permanent storage by default.

# ── MIME type whitelist (single source of truth) ──────────────────────────────

ALLOWED_IMAGE_MIMES: FrozenSet[str] = frozenset({
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/gif",
    "image/webp",
    "image/bmp",
    "image/tiff",
    "image/tif",
})

ALLOWED_DOCUMENT_MIMES: FrozenSet[str] = frozenset({
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain",
    "text/csv",
    "text/html",
    "text/markdown",
})

ALLOWED_AUDIO_MIMES: FrozenSet[str] = frozenset({
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/ogg",
    "audio/flac",
    "audio/x-flac",
    "audio/aac",
    "audio/webm",
    "audio/mp4",
})

ALLOWED_VIDEO_MIMES: FrozenSet[str] = frozenset({
    "video/mp4",
    "video/webm",
    "video/ogg",
    "video/mpeg",
    "video/quicktime",
    "video/x-msvideo",
    "video/x-matroska",
})

ALLOWED_MIMES_BY_TYPE: Dict[str, FrozenSet[str]] = {
    "image":    ALLOWED_IMAGE_MIMES,
    "document": ALLOWED_DOCUMENT_MIMES,
    "audio":    ALLOWED_AUDIO_MIMES,
    "video":    ALLOWED_VIDEO_MIMES,
}

ALL_ALLOWED_MIMES: FrozenSet[str] = frozenset(
    m for mimes in ALLOWED_MIMES_BY_TYPE.values() for m in mimes
)

# ── File extension → MIME type mapping (for MIME spoofing detection) ──────────

EXTENSION_TO_MIME: Dict[str, str] = {
    # Images
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png":  "image/png",
    ".gif":  "image/gif",
    ".webp": "image/webp",
    ".bmp":  "image/bmp",
    ".tiff": "image/tiff",
    ".tif":  "image/tiff",
    # Documents
    ".pdf":  "application/pdf",
    ".doc":  "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls":  "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt":  "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt":  "text/plain",
    ".csv":  "text/csv",
    ".html": "text/html",
    ".htm":  "text/html",
    ".md":   "text/markdown",
    # Audio
    ".mp3":  "audio/mpeg",
    ".wav":  "audio/wav",
    ".ogg":  "audio/ogg",
    ".flac": "audio/flac",
    ".aac":  "audio/aac",
    ".webm": "audio/webm",
    # Video
    ".mp4":  "video/mp4",
    ".mpeg": "video/mpeg",
    ".mov":  "video/quicktime",
    ".avi":  "video/x-msvideo",
    ".mkv":  "video/x-matroska",
}

# ── Media type from MIME (reverse lookup for validation) ─────────────────────

def media_type_from_mime(mime: str) -> str:
    """Return the media category ('image', 'document', 'audio', 'video') for a MIME type."""
    mime_lower = mime.lower().split(";")[0].strip()
    for media_type, mimes in ALLOWED_MIMES_BY_TYPE.items():
        if mime_lower in mimes:
            return media_type
    return "unknown"

# ── Dangerous directory prefixes (path safety) ────────────────────────────────

BLOCKED_PATH_PREFIXES: FrozenSet[str] = frozenset({
    # Windows system
    "c:\\windows",
    "c:\\program files",
    "c:\\programdata",
    "c:\\users\\all users",
    # Unix system
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
    "/bin",
    "/sbin",
    "/usr/bin",
    "/usr/sbin",
})

# ── Output formats ────────────────────────────────────────────────────────────

OUTPUT_FORMAT_TEXT      = "text"
OUTPUT_FORMAT_JSON      = "json"
OUTPUT_FORMAT_MARKDOWN  = "markdown"
OUTPUT_FORMAT_STRUCTURED = "structured"

SUPPORTED_OUTPUT_FORMATS: FrozenSet[str] = frozenset({
    OUTPUT_FORMAT_TEXT,
    OUTPUT_FORMAT_JSON,
    OUTPUT_FORMAT_MARKDOWN,
    OUTPUT_FORMAT_STRUCTURED,
})

# ── NVIDIA model access type constants ────────────────────────────────────────
# Stored in ModelDescriptor.metadata — informational only.
# Runtime eligibility determined by ProviderManager health, not these strings.

NVIDIA_ACCESS_HOSTED     = "hosted_api"       # integrate.api.nvidia.com/v1
NVIDIA_ACCESS_NIM        = "self_hosted_nim"  # requires local GPU + Docker
NVIDIA_ACCESS_OPEN       = "open_weights"     # Hugging Face + local inference
NVIDIA_ACCESS_UNKNOWN    = "unknown"

# ── Endpoint type constants ───────────────────────────────────────────────────

ENDPOINT_OPENAI_COMPAT  = "openai_compatible"  # /v1/chat/completions
ENDPOINT_CUSTOM         = "custom"             # model-specific REST API
ENDPOINT_GRPC           = "grpc"               # streaming gRPC (ASR)
ENDPOINT_UNKNOWN        = "unknown"
