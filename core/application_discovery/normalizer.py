"""
core/application_discovery/normalizer.py
==========================================
NEMO Phase 19B -- Application Discovery: Name Normalization & Deduplication

Provides deterministic normalization for application names, paths, and
deduplication identity keys.

Design:
  - Normalization is DETERMINISTIC — same input always produces same output.
  - Deduplication uses a PRIORITY order: AppUserModelId > exe path >
    install_location+name > name+publisher
  - Never merges two applications solely based on name similarity.
  - Extension removal (.exe, .lnk) happens explicitly, not implicitly.

Security note:
  - This module performs string operations only. No I/O, no execution.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from core.application_discovery.models import ApplicationRecord


# =============================================================================
# String normalization
# =============================================================================

# Tokens to strip from the end of shortcut/display names
_STRIP_SUFFIXES = (
    " (x64)", " (x86)", " (32-bit)", " (64-bit)",
    " setup", " installer", " uninstall", " portable",
)

# Publishers whose apps are flagged as potentially having duplicate names
_KNOWN_PUBLISHERS = {
    "microsoft corporation", "google llc", "apple inc.", "mozilla foundation",
    "adobe inc.", "valve corporation", "epic games", "spotify ab",
}


def normalize_name(name: str) -> str:
    """
    Return a deterministically normalized application name.

    Steps:
      1. Strip whitespace
      2. Lowercase
      3. Remove known trailing suffixes (setup, x64, etc.)
      4. Remove file extension if present (.exe, .lnk, .app)
      5. Collapse multiple spaces
      6. Strip punctuation from edges only
    """
    if not name:
        return ""
    s = name.strip().lower()
    # Remove known suffixes
    for sfx in _STRIP_SUFFIXES:
        if s.endswith(sfx):
            s = s[: -len(sfx)].rstrip()
    # Remove file extensions
    for ext in (".exe", ".lnk", ".app", ".msi"):
        if s.endswith(ext):
            s = s[: -len(ext)]
    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()
    # Remove leading/trailing punctuation (hyphens, underscores)
    s = s.strip("-_.")
    return s


def normalize_exe_name(exe: str) -> str:
    """Return lowercase exe filename without path or extension."""
    if not exe:
        return ""
    stem = Path(exe).stem.lower()
    return re.sub(r"\s+", " ", stem).strip()


def normalize_path(path: str) -> str:
    """Return a canonical, lowercase, forward-slash path."""
    if not path:
        return ""
    return path.strip().replace("\\", "/").lower()


def make_app_id(name: str, publisher: str = "") -> str:
    """
    Create a stable application_id from display name (+ optional publisher).

    Result: lowercase, spaces→underscores, only [a-z0-9_]
    Example: "Google Chrome" → "google_chrome"
    """
    base = normalize_name(name)
    if not base:
        base = name.lower().strip()
    # Replace spaces and special chars with underscores
    app_id = re.sub(r"[^a-z0-9]+", "_", base).strip("_")
    if not app_id:
        app_id = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "unknown_app"
    return app_id


# =============================================================================
# Deduplication identity key
# =============================================================================

def identity_key(record: ApplicationRecord) -> str:
    """
    Return the canonical deduplication key for a record.

    Priority (highest-confidence first):
      1. AppUserModelId (globally unique on Windows)
      2. Normalized absolute executable path
      3. Normalized install_location + normalized_name
      4. normalized_name + publisher

    Two records with the same identity_key are considered duplicates.
    """
    # 1. AppUserModelId — most unique
    if record.app_user_model_id:
        return f"uwp:{record.app_user_model_id.strip().lower()}"

    # 2. Normalized executable path
    exe_path = normalize_path(record.executable_path)
    if exe_path and len(exe_path) > 4:
        return f"exe:{exe_path}"

    # 3. Install location + name
    install = normalize_path(record.install_location)
    if install and len(install) > 4:
        return f"loc:{install}#{record.normalized_name}"

    # 4. Name + publisher (weakest — may still collide for common names)
    pub = record.publisher.strip().lower()
    return f"name:{record.normalized_name}#{pub}"


def records_are_duplicate(a: ApplicationRecord, b: ApplicationRecord) -> bool:
    """
    Return True if two records refer to the same application.

    Uses identity_key() as the primary mechanism.
    Also checks if their executable paths are the same normalized path.
    """
    if identity_key(a) == identity_key(b):
        return True
    # Cross-check exe paths (handles lnk+exe from different sources)
    if a.executable_path and b.executable_path:
        if normalize_path(a.executable_path) == normalize_path(b.executable_path):
            return True
    # Cross-check UWP IDs
    if a.app_user_model_id and b.app_user_model_id:
        if a.app_user_model_id.lower() == b.app_user_model_id.lower():
            return True
    return False


def merge_records(primary: ApplicationRecord, secondary: ApplicationRecord) -> ApplicationRecord:
    """
    Merge secondary into primary, filling gaps with secondary's data.

    Primary record wins on all fields that are already set.
    This allows higher-priority sources to override lower-priority ones.
    """
    import dataclasses
    updates: dict = {}

    for fld in dataclasses.fields(primary):
        primary_val = getattr(primary, fld.name)
        secondary_val = getattr(secondary, fld.name)

        # Skip fields that primary already has set
        if primary_val:
            continue
        if fld.name in ("discovered_at", "last_verified", "availability", "source"):
            continue  # never overwrite these with secondary values
        if secondary_val:
            updates[fld.name] = secondary_val

    if not updates:
        return primary

    return dataclasses.replace(primary, **updates)
