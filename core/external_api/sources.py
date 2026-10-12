"""
core/external_api/sources.py
==============================
NEMO Phase 22A -- External API Catalog: Source Abstractions

Defines:
  - CatalogSource (ABC) — interface for all catalog sources.
  - SourceResult         — what every source scan returns.
  - PublicApisCatalogSource — reads the local public-apis JSON fixture.

Architecture invariants:
  - Every source MUST return a SourceResult, never raise.
  - Sources are DATA COLLECTION ONLY.  No API execution, no network.
  - Source-specific parsing is ISOLATED from the normalized domain model.
  - Network operations are FORBIDDEN.  If source data is not available
    locally, the source returns an empty SourceResult with an error message.
  - Source parsing failures are logged and counted; they do not abort
    the entire ingestion pipeline.

public-apis source format (JSON fixture):
  The public-apis catalog is distributed as a Markdown table in the
  upstream repository.  For Phase 22A we consume a pre-converted JSON
  fixture at data/public_apis_catalog.json.  Converting the upstream
  Markdown to this fixture is a one-time offline operation; no network
  request occurs during catalog ingestion.

  Expected JSON structure:
    [
      {
        "API":         "Cat Facts",
        "Description": "Daily cat facts",
        "Auth":        "",
        "HTTPS":       "Yes",
        "CORS":        "no",
        "Link":        "https://alexwohlbruck.github.io/cat-facts/",
        "Category":    "Animals"
      },
      ...
    ]

  Fields "API" and "Category" are required.
  All other fields are optional and may be empty strings.
"""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
)
from core.external_api.normalizer import (
    make_catalog_id,
    normalize_api_name,
    normalize_category,
    normalize_url,
)

log = logging.getLogger("orbit.external_api.sources")

_MAX_FIELD_LEN = 2048


# =============================================================================
# SourceResult — returned by every CatalogSource.fetch()
# =============================================================================


@dataclass
class SourceResult:
    """Result from a single catalog source fetch."""

    source_type:   CatalogSourceType
    raw_entries:   List[Dict[str, Any]]  = field(default_factory=list)
    success:       bool                  = True
    error:         str                   = ""
    duration_s:    float                 = 0.0
    source_path:   str                   = ""

    @property
    def entry_count(self) -> int:
        return len(self.raw_entries)


# =============================================================================
# CatalogSource — ABC
# =============================================================================


class CatalogSource(ABC):
    """
    Abstract base class for all external API catalog sources.

    Subclasses implement fetch() to return raw catalog entries.
    Parsing raw entries into ApiCatalogRecord is performed by the
    ingestion pipeline, not by sources themselves.

    Contract:
      - fetch() MUST NOT make network requests.
      - fetch() MUST NOT raise — catch all exceptions and return
        SourceResult(success=False, error=...).
      - fetch() MUST return raw entries as dicts for the ingestion
        pipeline to normalize.
    """

    @abstractmethod
    def fetch(self) -> SourceResult:
        """
        Fetch raw catalog entries from this source.

        Returns SourceResult.  Never raises.
        """

    @property
    @abstractmethod
    def source_type(self) -> CatalogSourceType:
        """The CatalogSourceType enum value for this source."""


# =============================================================================
# PublicApisCatalogSource
# =============================================================================


# Auth string normalisation map for the public-apis catalog format
_AUTH_MAP: Dict[str, ApiAuthScheme] = {
    "":              ApiAuthScheme.NONE,
    "no":            ApiAuthScheme.NONE,
    "none":          ApiAuthScheme.NONE,
    "apikey":        ApiAuthScheme.API_KEY,
    "api_key":       ApiAuthScheme.API_KEY,
    "api-key":       ApiAuthScheme.API_KEY,
    "oauth":         ApiAuthScheme.OAUTH,
    "user-agent":    ApiAuthScheme.USER_AGENT,
    "x-mashape-key": ApiAuthScheme.X_MASHAPE,
}


def _parse_auth(raw: str) -> ApiAuthScheme:
    """Map a raw auth string from the public-apis source to ApiAuthScheme."""
    if raw is None:
        return ApiAuthScheme.UNKNOWN
    return _AUTH_MAP.get(raw.strip().lower(), ApiAuthScheme.UNKNOWN)


def _parse_bool_field(raw: str, yes_value: str = "yes") -> bool:
    """Return True if the raw string matches the yes_value (case-insensitive)."""
    if not raw:
        return False
    return raw.strip().lower() == yes_value.lower()


class PublicApisCatalogSource(CatalogSource):
    """
    Reads the public-apis catalog from a local JSON fixture file.

    The fixture is at data/public_apis_catalog.json by default.
    No network requests are made.  If the file does not exist,
    returns an empty SourceResult with an explanatory error message.

    The upstream public-apis catalog is available at:
      https://github.com/public-apis/public-apis
    Converting its Markdown README to the JSON fixture used here is a
    one-time OFFLINE operation.  That conversion is explicitly deferred —
    see DEFERRED in the README.

    Parameters
    ----------
    catalog_path : Path | None
        Path to the JSON fixture file.  Defaults to
        <project_root>/data/public_apis_catalog.json.
    """

    def __init__(self, catalog_path: Optional[Path] = None) -> None:
        if catalog_path is None:
            # Resolve relative to project root (two levels above core/)
            catalog_path = (
                Path(__file__).resolve().parent.parent.parent
                / "data"
                / "public_apis_catalog.json"
            )
        self._path: Path = catalog_path

    @property
    def source_type(self) -> CatalogSourceType:
        return CatalogSourceType.PUBLIC_APIS

    def fetch(self) -> SourceResult:
        """
        Load raw entries from the local JSON fixture.

        Returns SourceResult(success=False) if the file is absent or
        corrupt.  Never makes a network request.
        """
        t0 = time.perf_counter()

        if not self._path.exists():
            msg = (
                f"public-apis catalog fixture not found at {self._path}. "
                "Network fetch is deferred (Phase 22A safety invariant). "
                "To populate: run scripts/fetch_public_apis_catalog.py "
                "(offline tool, not yet implemented)."
            )
            log.warning("[PUBLIC_APIS] %s", msg)
            return SourceResult(
                source_type=CatalogSourceType.PUBLIC_APIS,
                success=False,
                error=msg,
                duration_s=time.perf_counter() - t0,
                source_path=str(self._path),
            )

        try:
            raw_text = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            msg = f"Could not read catalog file {self._path}: {exc}"
            log.warning("[PUBLIC_APIS] %s", msg)
            return SourceResult(
                source_type=CatalogSourceType.PUBLIC_APIS,
                success=False,
                error=msg,
                duration_s=time.perf_counter() - t0,
                source_path=str(self._path),
            )

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            msg = f"JSON parse error in {self._path}: {exc}"
            log.warning("[PUBLIC_APIS] %s", msg)
            return SourceResult(
                source_type=CatalogSourceType.PUBLIC_APIS,
                success=False,
                error=msg,
                duration_s=time.perf_counter() - t0,
                source_path=str(self._path),
            )

        if not isinstance(data, list):
            msg = (
                f"Expected a JSON array in {self._path}, "
                f"got {type(data).__name__}."
            )
            log.warning("[PUBLIC_APIS] %s", msg)
            return SourceResult(
                source_type=CatalogSourceType.PUBLIC_APIS,
                success=False,
                error=msg,
                duration_s=time.perf_counter() - t0,
                source_path=str(self._path),
            )

        duration = time.perf_counter() - t0
        log.info(
            "[PUBLIC_APIS] Loaded %d raw entries from %s (%.3fs)",
            len(data),
            self._path,
            duration,
        )
        return SourceResult(
            source_type=CatalogSourceType.PUBLIC_APIS,
            raw_entries=data,
            success=True,
            duration_s=duration,
            source_path=str(self._path),
        )

    def parse_entry(
        self,
        entry: Dict[str, Any],
        row_index: int,
    ) -> Optional[ApiCatalogRecord]:
        """
        Parse a single raw dict from the public-apis fixture into an
        ApiCatalogRecord.

        Returns None if the entry is unrecoverably malformed (missing
        required fields).  Caller records the skip reason.

        Field mapping:
          "API"         → name (required)
          "Description" → description
          "Auth"        → auth_scheme / auth_raw
          "HTTPS"       → https
          "CORS"        → cors
          "Link"        → documentation_url
          "Category"    → category (required)
        """
        if not isinstance(entry, dict):
            log.debug("[PUBLIC_APIS] Row %d: not a dict — skipped", row_index)
            return None

        raw_name = _safe_str(entry.get("API", ""))
        raw_cat  = _safe_str(entry.get("Category", ""))

        if not raw_name:
            log.debug("[PUBLIC_APIS] Row %d: missing API name — skipped", row_index)
            return None
        if not raw_cat:
            log.debug(
                "[PUBLIC_APIS] Row %d (%r): missing Category — skipped",
                row_index, raw_name,
            )
            return None

        norm_name = normalize_api_name(raw_name)
        norm_cat  = normalize_category(raw_cat)
        catalog_id = make_catalog_id(raw_name, raw_cat)

        raw_auth = _safe_str(entry.get("Auth", ""))
        auth_scheme = _parse_auth(raw_auth)

        raw_https = _safe_str(entry.get("HTTPS", ""))
        https = HttpsPolicy.YES if _parse_bool_field(raw_https, "yes") else (
            HttpsPolicy.NO if raw_https.lower() == "no" else HttpsPolicy.UNKNOWN
        )

        raw_cors = _safe_str(entry.get("CORS", ""))
        cors = (
            CorsPolicy.YES if raw_cors.lower() in ("yes", "unknown", "true") else
            CorsPolicy.NO  if raw_cors.lower() == "no" else
            CorsPolicy.UNKNOWN
        )
        # public-apis uses "unknown" CORS to mean the status is unknown
        if raw_cors.lower() == "unknown":
            cors = CorsPolicy.UNKNOWN

        raw_link = _safe_str(entry.get("Link", ""))
        doc_url  = normalize_url(raw_link) if raw_link else None

        raw_desc = _safe_str(entry.get("Description", ""))

        tags: list = []
        if norm_cat:
            tags.append(norm_cat)

        return ApiCatalogRecord(
            catalog_id=catalog_id,
            name=raw_name,
            normalized_name=norm_name,
            description=raw_desc,
            category=raw_cat,
            normalized_category=norm_cat,
            source_type=CatalogSourceType.PUBLIC_APIS,
            documentation_url=doc_url,
            base_url=None,          # public-apis does not provide base URLs
            auth_scheme=auth_scheme,
            auth_raw=raw_auth or None,
            https=https,
            cors=cors,
            has_contract=False,     # Phase 22A: no contract resolution
            contract_url=None,
            lifecycle_state=CatalogLifecycleState.PARSED,
            provenance={
                "source":    "public-apis",
                "row_index": row_index,
                "raw_entry": {k: v for k, v in entry.items()},
            },
            tags=tags,
        )


# =============================================================================
# Utility
# =============================================================================


def _safe_str(value: object, max_len: int = _MAX_FIELD_LEN) -> str:
    """Coerce to str, strip whitespace, truncate.  Never raises."""
    try:
        s = str(value).strip()
        return s[:max_len] if len(s) > max_len else s
    except Exception:
        return ""
