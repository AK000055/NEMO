"""
core/external_api/config.py
==============================
NEMO Phase 22A -- External API Catalog: Configuration

Explicit, inspectable configuration for the external API catalog subsystem.

All settings are plain dataclass fields with typed defaults.
No environment variable reads for secrets (Phase 22A has none).
No hidden global singletons — callers construct ExternalApiCatalogConfig
explicitly.

Settings cover:
  - Source fixture path
  - Cache path and TTL
  - Search thresholds and limits
  - Ingestion behavior
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def _default_fixture_path() -> Path:
    """Resolve the default public-apis fixture path relative to project root."""
    return (
        Path(__file__).resolve().parent.parent.parent
        / "data"
        / "public_apis_catalog.json"
    )


def _default_cache_path() -> Path:
    """Resolve the default cache path relative to project root."""
    return (
        Path(__file__).resolve().parent.parent.parent
        / "data"
        / "external_api_catalog_cache.json"
    )


@dataclass
class ExternalApiCatalogConfig:
    """
    Configuration for the Phase 22A external API catalog subsystem.

    All paths are resolved at construction time.
    No network addresses, credentials, or API keys are stored here.

    Fields
    ------
    fixture_path : Path
        Path to the local public-apis JSON fixture file.
        Default: data/public_apis_catalog.json

    cache_path : Path
        Path to the on-disk catalog cache.
        Default: data/external_api_catalog_cache.json

    cache_ttl_seconds : int
        How many seconds the cache remains fresh.
        Default: 3600 (1 hour).

    use_cache : bool
        Whether to read/write the disk cache.
        Default: True.

    search_default_limit : int
        Default maximum number of search results.
        Default: 10.

    search_default_threshold : float
        Default minimum SequenceMatcher score for search results.
        Default: 0.40.

    find_by_name_threshold : float
        Minimum fuzzy score for find_by_name().
        Default: 0.50.

    max_records_per_source : int
        Hard cap on records ingested from any single source.
        Prevents runaway memory use from adversarial fixture files.
        Default: 10_000.
    """

    fixture_path:            Path   = field(default_factory=_default_fixture_path)
    cache_path:              Path   = field(default_factory=_default_cache_path)
    cache_ttl_seconds:       int    = 3600
    use_cache:               bool   = True
    search_default_limit:    int    = 10
    search_default_threshold: float = 0.40
    find_by_name_threshold:  float  = 0.50
    max_records_per_source:  int    = 10_000
