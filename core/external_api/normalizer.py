"""
core/external_api/normalizer.py
=================================
NEMO Phase 22A -- External API Catalog: Normalization & Deduplication

Provides deterministic normalization for API names, categories, URLs,
and deduplication identity keys.

Design:
  - All normalization functions are PURE and DETERMINISTIC.
    Same input always produces the same output.
  - Deduplication identity key priority:
      1. Exact normalized name + category (strongest)
      2. Normalized name alone (weaker — may over-merge in future phases)
  - Never merges records solely on description similarity.
  - URL normalization strips trailing slashes and lowercases the scheme/host.
  - This module performs string operations ONLY.
    No I/O, no network access, no subprocess calls.

Security note:
  - Input strings are treated as untrusted catalog data.
  - Maximum lengths are enforced to prevent DoS from oversized records.
"""

from __future__ import annotations

import re
from typing import Optional

from core.external_api.models import ApiCatalogRecord


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MAX_FIELD_LEN = 2048  # Maximum accepted length for any string field
_MAX_URL_LEN   = 1024  # Maximum accepted length for a URL field


# ---------------------------------------------------------------------------
# String normalization helpers
# ---------------------------------------------------------------------------


def _truncate(s: str, max_len: int = _MAX_FIELD_LEN) -> str:
    """Truncate a string to max_len characters.  Never raises."""
    if not s:
        return ""
    return s[:max_len] if len(s) > max_len else s


def normalize_api_name(name: str) -> str:
    """
    Return a deterministically normalized API name.

    Steps:
      1. Strip leading/trailing whitespace
      2. Lowercase
      3. Collapse multiple internal whitespace sequences to a single space
      4. Remove leading/trailing punctuation (hyphens, underscores, dots)
      5. Truncate to _MAX_FIELD_LEN

    Example: "  Open Weather Map  " → "open weather map"
    """
    if not name:
        return ""
    s = _truncate(name.strip()).lower()
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("-_.")
    return s


def normalize_category(category: str) -> str:
    """
    Return a deterministically normalized category label.

    Example: "  Animals  " → "animals"
    """
    if not category:
        return ""
    s = _truncate(category.strip()).lower()
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("-_.")
    return s


def normalize_url(url: Optional[str]) -> Optional[str]:
    """
    Return a lightly normalized URL or None.

    - Strips leading/trailing whitespace
    - Lowercases scheme and host only (path casing preserved)
    - Strips one trailing slash from the path root
    - Rejects values longer than _MAX_URL_LEN
    - Returns None for empty, None, or excessively long inputs

    Security: never follows, fetches, or validates the URL.
    """
    if not url:
        return None
    url = url.strip()
    if not url or len(url) > _MAX_URL_LEN:
        return None
    # Lowercase scheme + host portion only
    # Match: scheme://[userinfo@]host[:port][/path...]
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+\-.]*://[^/]*)(.*)", url)
    if m:
        prefix = m.group(1).lower()
        rest   = m.group(2)
        url    = prefix + rest
    # Strip single trailing slash at path root
    if url.endswith("/") and url.count("/") > 2:
        url = url.rstrip("/")
    return url or None


def make_catalog_id(name: str, category: str = "") -> str:
    """
    Create a stable catalog_id from API name (+ optional category).

    Result: lowercase, spaces→underscores, only [a-z0-9_]
    Maximum length: 128 characters.

    Examples:
      "Open Weather Map", "Weather" → "open_weather_map_weather"
      "Cat Facts", ""              → "cat_facts"
    """
    norm_name = normalize_api_name(name)
    if not norm_name:
        norm_name = name.lower().strip()

    parts = [re.sub(r"[^a-z0-9]+", "_", norm_name).strip("_")]

    norm_cat = normalize_category(category)
    if norm_cat:
        cat_slug = re.sub(r"[^a-z0-9]+", "_", norm_cat).strip("_")
        if cat_slug:
            parts.append(cat_slug)

    catalog_id = "_".join(p for p in parts if p)
    if not catalog_id:
        catalog_id = "unknown_api"

    return catalog_id[:128]


# ---------------------------------------------------------------------------
# Deduplication identity key
# ---------------------------------------------------------------------------


def catalog_identity_key(record: ApiCatalogRecord) -> str:
    """
    Return the canonical deduplication key for a catalog record.

    Priority (most specific first):
      1. normalized_name + normalized_category  (e.g. "cat_facts#animals")
      2. normalized_name alone                  (e.g. "cat_facts")

    Two records with the same key are considered duplicates.
    The higher-priority source record is kept on merge.
    """
    name_part = record.normalized_name or normalize_api_name(record.name)
    cat_part  = record.normalized_category or normalize_category(record.category)

    if name_part and cat_part:
        return f"{name_part}#{cat_part}"
    return name_part or record.catalog_id or "unknown"


def records_are_duplicate(
    a: ApiCatalogRecord,
    b: ApiCatalogRecord,
) -> bool:
    """
    Return True if two catalog records refer to the same external API.

    Uses catalog_identity_key() as the primary criterion.
    Also checks documentation_url equality when both are present.
    """
    if catalog_identity_key(a) == catalog_identity_key(b):
        return True
    # Secondary: same documentation URL → same API
    if a.documentation_url and b.documentation_url:
        if normalize_url(a.documentation_url) == normalize_url(b.documentation_url):
            return True
    return False
