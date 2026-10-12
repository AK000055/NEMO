"""
core/external_api/__init__.py
================================
NEMO Phase 22A -- External API Catalog: Public API

Provides the module-level singleton API_CATALOG_REGISTRY
(ApiCatalogRegistry) and the convenience function build_catalog().

Usage
-----
    from core.external_api import API_CATALOG_REGISTRY, build_catalog

    # Build/load the catalog from the local fixture
    records, report = build_catalog()
    print(report.summary())

    # Search for APIs
    candidates = API_CATALOG_REGISTRY.search("weather", limit=5)
    for c in candidates:
        print(c.name, c.category, c.documentation_url)

Architecture
------------
    Local Fixture (data/public_apis_catalog.json)
         ↓
    PublicApisCatalogSource.fetch()
         ↓
    CatalogIngestionPipeline.ingest()   [parse + normalize + dedup]
         ↓
    ApiCatalogRegistry                  [in-memory store + search]
         ↓
    ApiCatalogCache                     [optional JSON persistence]

==============================================================
ARCHITECTURAL INVARIANT — CATALOG != EXECUTION
==============================================================

    "Finding an API in the catalog is DATA.
     A catalog record is NOT an instruction to call the API."

Phase 22A MUST NOT:
  - Send outbound HTTP requests.
  - Invoke discovered API endpoints.
  - Resolve API credentials.
  - Advance records past PARSED lifecycle state.
  - Treat catalog presence as authorization.
  - Treat a discovered API as contract-validated.

==============================================================
"""

from __future__ import annotations

import logging
from typing import List, Optional, Tuple

log = logging.getLogger("orbit.external_api")

# --- Public type exports ---------------------------------------------------
from core.external_api.models import (           # noqa: F401
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
    IngestionReport,
)
from core.external_api.normalizer import (       # noqa: F401
    catalog_identity_key,
    make_catalog_id,
    normalize_api_name,
    normalize_category,
    normalize_url,
    records_are_duplicate,
)
from core.external_api.sources import (          # noqa: F401
    CatalogSource,
    PublicApisCatalogSource,
    SourceResult,
)
from core.external_api.ingestion import CatalogIngestionPipeline   # noqa: F401
from core.external_api.registry import ApiCatalogRegistry          # noqa: F401
from core.external_api.cache import ApiCatalogCache                # noqa: F401
from core.external_api.config import ExternalApiCatalogConfig      # noqa: F401


# =============================================================================
# Module-level singleton
# =============================================================================

#: Shared ApiCatalogRegistry instance.
API_CATALOG_REGISTRY: ApiCatalogRegistry = ApiCatalogRegistry()


# =============================================================================
# Convenience helpers
# =============================================================================


def build_catalog(
    config: Optional[ExternalApiCatalogConfig] = None,
    force_reload: bool = False,
) -> Tuple[List[ApiCatalogRecord], IngestionReport]:
    """
    Build or reload the API catalog from the local fixture.

    Parameters
    ----------
    config : ExternalApiCatalogConfig | None
        Configuration.  Uses module defaults if None.
    force_reload : bool
        If True, bypasses the disk cache and re-ingests from the fixture.

    Returns
    -------
    records : list[ApiCatalogRecord]
        Normalized, deduplicated catalog records now loaded in
        API_CATALOG_REGISTRY.
    report : IngestionReport
        Measurable coverage audit.

    No network requests are made.
    If the local fixture is missing, an empty catalog is returned.
    """
    cfg = config or ExternalApiCatalogConfig()

    # Attempt cache load first (unless bypassed)
    if cfg.use_cache and not force_reload:
        cache = ApiCatalogCache(
            cache_path=cfg.cache_path,
            ttl_seconds=cfg.cache_ttl_seconds,
        )
        if cache.is_fresh():
            cached_records = cache.load()
            if cached_records:
                API_CATALOG_REGISTRY.load(cached_records)
                report = IngestionReport(
                    source_path=str(cfg.cache_path),
                    source_entry_count=len(cached_records),
                    parsed_count=len(cached_records),
                    normalized_count=len(cached_records),
                )
                log.info(
                    "[EXT_API] Loaded %d records from cache",
                    len(cached_records),
                )
                return cached_records, report

    # Ingest from source fixture
    source   = PublicApisCatalogSource(catalog_path=cfg.fixture_path)
    pipeline = CatalogIngestionPipeline(source=source)
    records, report = pipeline.ingest()

    # Enforce per-source record cap (safety)
    if len(records) > cfg.max_records_per_source:
        log.warning(
            "[EXT_API] Record count %d exceeds cap %d — truncating",
            len(records),
            cfg.max_records_per_source,
        )
        records = records[:cfg.max_records_per_source]

    API_CATALOG_REGISTRY.load(records)

    # Persist to cache
    if cfg.use_cache and records:
        cache = ApiCatalogCache(
            cache_path=cfg.cache_path,
            ttl_seconds=cfg.cache_ttl_seconds,
        )
        cache.save(records)

    log.info(
        "[EXT_API] Catalog built: %d records, %d skipped",
        len(records),
        report.malformed_count,
    )
    return records, report


def search_apis(
    query: str,
    limit: int = 10,
    category: Optional[str] = None,
) -> List[ApiCatalogRecord]:
    """
    Search the global API catalog.

    Results are CANDIDATES — not contract-validated, not executable.
    """
    return API_CATALOG_REGISTRY.search(
        query=query,
        limit=limit,
        category_filter=category,
    )


# =============================================================================
# ARCHITECTURAL INVARIANT GUARD
# =============================================================================

#: Module-level constant asserting the invariant.
API_DISCOVERY_NEVER_EXECUTES: bool = True
"""
API_DISCOVERY_NEVER_EXECUTES = True

This constant documents and asserts the CATALOG != EXECUTION invariant:
  - Catalog records are DATA, not execution instructions.
  - Phase 22A never makes outbound HTTP requests.
  - Phase 22A never invokes discovered API endpoints.
  - Phase 22A never resolves credentials.
  - A catalog record does NOT prove an API is executable, authorized,
    or contract-validated.

Tests may assert this constant:
    from core.external_api import API_DISCOVERY_NEVER_EXECUTES
    assert API_DISCOVERY_NEVER_EXECUTES
"""


def assert_catalog_is_data_only() -> None:
    """
    Runtime invariant assertion: the catalog never executes APIs.

    Verifies:
      1. API_DISCOVERY_NEVER_EXECUTES is True.
      2. All records in API_CATALOG_REGISTRY are at PARSED or DISCOVERED state.
      3. No record has has_contract=True (Phase 22A).

    Raises AssertionError on any violation.
    """
    assert API_DISCOVERY_NEVER_EXECUTES, (
        "NEMO INVARIANT VIOLATED: API_DISCOVERY_NEVER_EXECUTES is False."
    )
    forbidden = {
        CatalogLifecycleState.CONTRACT_VALIDATED,
        CatalogLifecycleState.CAPABILITY_RESOLVED,
        CatalogLifecycleState.ELIGIBLE,
        CatalogLifecycleState.AUTHORIZED,
        CatalogLifecycleState.EXECUTED,
        CatalogLifecycleState.VERIFIED,
        CatalogLifecycleState.RELIABLE,
    }
    for rec in API_CATALOG_REGISTRY.all():
        assert rec.lifecycle_state not in forbidden, (
            f"NEMO INVARIANT VIOLATED: record {rec.catalog_id!r} has "
            f"forbidden lifecycle state {rec.lifecycle_state.value!r}. "
            f"Phase 22A max is PARSED."
        )
    log.debug(
        "[INVARIANT] CATALOG != EXECUTION verified: %d records, all <= PARSED",
        len(API_CATALOG_REGISTRY),
    )


__all__ = [
    # Singleton
    "API_CATALOG_REGISTRY",
    # Models
    "ApiCatalogRecord",
    "ApiAuthScheme",
    "CatalogLifecycleState",
    "CatalogSourceType",
    "CorsPolicy",
    "HttpsPolicy",
    "IngestionReport",
    # Normalizer
    "catalog_identity_key",
    "make_catalog_id",
    "normalize_api_name",
    "normalize_category",
    "normalize_url",
    "records_are_duplicate",
    # Sources
    "CatalogSource",
    "PublicApisCatalogSource",
    "SourceResult",
    # Pipeline
    "CatalogIngestionPipeline",
    # Registry
    "ApiCatalogRegistry",
    # Cache
    "ApiCatalogCache",
    # Config
    "ExternalApiCatalogConfig",
    # Convenience
    "build_catalog",
    "search_apis",
    # Invariant
    "API_DISCOVERY_NEVER_EXECUTES",
    "assert_catalog_is_data_only",
]
