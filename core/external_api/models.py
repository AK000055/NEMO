"""
core/external_api/models.py
============================
NEMO Phase 22A -- External API Catalog: Domain Models

Defines the canonical ApiCatalogRecord used throughout the external API
catalog subsystem.

Design:
  - ApiCatalogRecord is the normalized, source-agnostic catalog record.
  - CatalogLifecycleState tracks where in the discovery pipeline the
    record currently sits.  Phase 22A records are capped at PARSED.
  - ApiAuthScheme represents authentication metadata as found in the
    source; it does NOT resolve credentials.
  - IngestionReport is returned by the ingestion pipeline and carries
    measurable audit coverage metrics.

Security invariants:
  - Records are DATA only.  No network requests, no execution, no
    credential resolution happens in this module.
  - Unknown/missing fields are represented explicitly (None / UNKNOWN
    enum values) rather than filled with plausible guesses.
  - CatalogLifecycleState enforces the chain:
      DISCOVERED → PARSED → CONTRACT_VALIDATED → CAPABILITY_RESOLVED
      → ELIGIBLE → AUTHORIZED → EXECUTED → VERIFIED → RELIABLE
    Phase 22A MUST NOT advance records past PARSED.

DISCOVERY != PARSED != CONTRACT_VALIDATED != CAPABILITY_RESOLVED
!= ELIGIBLE != AUTHORIZED != EXECUTED != VERIFIED != RELIABLE
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# Enumerations
# =============================================================================


class CatalogLifecycleState(str, Enum):
    """
    Lifecycle stage of a catalog record.

    Phase 22A may only advance records to PARSED.
    Later stages are defined here for architectural completeness but
    MUST NOT be assigned by any Phase 22A code path.
    """

    DISCOVERED         = "discovered"          # raw entry found in source
    PARSED             = "parsed"              # normalized domain record created
    CONTRACT_VALIDATED = "contract_validated"  # OpenAPI/schema confirmed — Phase 22B+
    CAPABILITY_RESOLVED = "capability_resolved"  # capabilities mapped — Phase 22C+
    ELIGIBLE           = "eligible"            # passed policy checks — Phase 22D+
    AUTHORIZED         = "authorized"          # authorization confirmed — Phase 22E+
    EXECUTED           = "executed"            # API call made — NEVER in Phase 22A
    VERIFIED           = "verified"            # response validated — NEVER in Phase 22A
    RELIABLE           = "reliable"            # track record established — future phase
    UNKNOWN            = "unknown"             # state not determined


class ApiAuthScheme(str, Enum):
    """
    Authentication scheme as declared by the source catalog.

    This is METADATA from the catalog.  It does not imply that
    credentials exist, have been resolved, or are usable.
    """

    NONE       = "none"         # No authentication required (public API)
    API_KEY    = "apiKey"       # API key (header, query param, etc.)
    OAUTH      = "OAuth"        # OAuth 1.0 / 2.0
    USER_AGENT = "User-Agent"   # Requires a User-Agent header
    X_MASHAPE  = "X-Mashape-Key"  # RapidAPI / Mashape key
    UNKNOWN    = "unknown"      # Auth type present but unrecognised


class CatalogSourceType(str, Enum):
    """Identifies which source produced a catalog record."""

    PUBLIC_APIS = "public-apis"   # github.com/public-apis/public-apis
    LOCAL_FILE  = "local_file"    # user-supplied local JSON/YAML fixture
    UNKNOWN     = "unknown"


class HttpsPolicy(str, Enum):
    """Whether the API supports/requires HTTPS."""

    YES     = "yes"
    NO      = "no"
    UNKNOWN = "unknown"


class CorsPolicy(str, Enum):
    """Cross-origin resource sharing policy as reported by source."""

    YES     = "yes"
    NO      = "no"
    UNKNOWN = "unknown"


# =============================================================================
# ApiCatalogRecord
# =============================================================================


@dataclass
class ApiCatalogRecord:
    """
    Normalized, source-agnostic record for a discovered external API.

    Fields
    ------
    catalog_id : str
        Deterministic, stable identifier derived from name + category.
        Example: "cats_animals"
    name : str
        Raw API name from the catalog source.
    normalized_name : str
        Lowercase, whitespace-collapsed name for matching.
    description : str
        Human-readable description as provided by source.
        Empty string if not provided — never synthesised.
    category : str
        Source category label (e.g. "Animals", "Finance").
        Empty string if unknown.
    normalized_category : str
        Lowercase normalized category for search.
    source_type : CatalogSourceType
        Which catalog source produced this record.
    documentation_url : Optional[str]
        URL to the API documentation page, as declared in source.
        None if the source did not provide it.
    base_url : Optional[str]
        Declared API base URL, if the source provides it.
        None if not provided.  NEVER inferred or guessed.
    auth_scheme : ApiAuthScheme
        Authentication scheme as declared.  UNKNOWN if not parseable.
    auth_raw : Optional[str]
        Raw authentication string from source, preserved for auditing.
        None if absent.
    https : HttpsPolicy
        Whether the API supports HTTPS, per source.
    cors : CorsPolicy
        CORS support, per source.
    has_contract : bool
        True only if a machine-readable contract (OpenAPI/Swagger) URL
        is confirmed.  Phase 22A sets this to False for all records.
    contract_url : Optional[str]
        URL to a machine-readable contract spec, if known.
        None in Phase 22A — deferred to Phase 22B+.
    lifecycle_state : CatalogLifecycleState
        Current lifecycle state.  Phase 22A max: PARSED.
    provenance : Dict[str, Any]
        Source-specific metadata preserved for auditing.
        E.g. {"source_row_index": 42, "source_file": "public_apis.json"}
    discovered_at : float
        Unix timestamp when this record entered the catalog.
    catalog_version : str
        Version of the catalog schema that produced this record.
    tags : List[str]
        Optional additional search tags derived from description/category.

    Invariants
    ----------
    - Unknown fields are None / UNKNOWN enum value — never invented.
    - lifecycle_state MUST NOT exceed PARSED in Phase 22A.
    - has_contract MUST be False in Phase 22A.
    - base_url MUST NOT be inferred from documentation_url.
    - auth_scheme METADATA only — does not imply credentials exist.
    """

    catalog_id:           str
    name:                 str
    normalized_name:      str
    description:          str                  = ""
    category:             str                  = ""
    normalized_category:  str                  = ""
    source_type:          CatalogSourceType    = CatalogSourceType.UNKNOWN
    documentation_url:    Optional[str]        = None
    base_url:             Optional[str]        = None
    auth_scheme:          ApiAuthScheme        = ApiAuthScheme.UNKNOWN
    auth_raw:             Optional[str]        = None
    https:                HttpsPolicy          = HttpsPolicy.UNKNOWN
    cors:                 CorsPolicy           = CorsPolicy.UNKNOWN
    has_contract:         bool                 = False
    contract_url:         Optional[str]        = None
    lifecycle_state:      CatalogLifecycleState = CatalogLifecycleState.PARSED
    provenance:           Dict[str, Any]       = field(default_factory=dict)
    discovered_at:        float                = field(default_factory=time.time)
    catalog_version:      str                  = "22a"
    tags:                 List[str]            = field(default_factory=list)

    # ------------------------------------------------------------------
    # Lifecycle guard
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        """Enforce Phase 22A lifecycle cap immediately on construction."""
        _PHASE_22A_FORBIDDEN = {
            CatalogLifecycleState.CONTRACT_VALIDATED,
            CatalogLifecycleState.CAPABILITY_RESOLVED,
            CatalogLifecycleState.ELIGIBLE,
            CatalogLifecycleState.AUTHORIZED,
            CatalogLifecycleState.EXECUTED,
            CatalogLifecycleState.VERIFIED,
            CatalogLifecycleState.RELIABLE,
        }
        if self.lifecycle_state in _PHASE_22A_FORBIDDEN:
            raise ValueError(
                f"Phase 22A catalog records may not advance beyond PARSED. "
                f"Attempted state: {self.lifecycle_state.value!r}. "
                f"States DISCOVERED and PARSED are the only valid Phase 22A states."
            )

    # ------------------------------------------------------------------
    # Convenience predicates
    # ------------------------------------------------------------------

    def has_documentation(self) -> bool:
        """True if a documentation URL is present."""
        return bool(self.documentation_url)

    def has_base_url(self) -> bool:
        """True if a base URL is declared in the source."""
        return bool(self.base_url)

    def requires_auth(self) -> bool:
        """True if the declared auth scheme is not NONE."""
        return self.auth_scheme not in (ApiAuthScheme.NONE, ApiAuthScheme.UNKNOWN)

    def supports_https(self) -> bool:
        """True only when HTTPS is explicitly YES — not when UNKNOWN."""
        return self.https == HttpsPolicy.YES

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id":          self.catalog_id,
            "name":                self.name,
            "normalized_name":     self.normalized_name,
            "description":         self.description,
            "category":            self.category,
            "normalized_category": self.normalized_category,
            "source_type":         self.source_type.value,
            "documentation_url":   self.documentation_url,
            "base_url":            self.base_url,
            "auth_scheme":         self.auth_scheme.value,
            "auth_raw":            self.auth_raw,
            "https":               self.https.value,
            "cors":                self.cors.value,
            "has_contract":        self.has_contract,
            "contract_url":        self.contract_url,
            "lifecycle_state":     self.lifecycle_state.value,
            "provenance":          self.provenance,
            "discovered_at":       self.discovered_at,
            "catalog_version":     self.catalog_version,
            "tags":                self.tags,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ApiCatalogRecord":
        def _safe_enum(enum_cls, val, default):
            try:
                return enum_cls(val)
            except (ValueError, KeyError):
                return default

        lifecycle = _safe_enum(
            CatalogLifecycleState,
            d.get("lifecycle_state", "parsed"),
            CatalogLifecycleState.PARSED,
        )
        # Clamp forbidden states on deserialization (defense in depth)
        _FORBIDDEN = {
            CatalogLifecycleState.CONTRACT_VALIDATED,
            CatalogLifecycleState.CAPABILITY_RESOLVED,
            CatalogLifecycleState.ELIGIBLE,
            CatalogLifecycleState.AUTHORIZED,
            CatalogLifecycleState.EXECUTED,
            CatalogLifecycleState.VERIFIED,
            CatalogLifecycleState.RELIABLE,
        }
        if lifecycle in _FORBIDDEN:
            lifecycle = CatalogLifecycleState.PARSED

        return cls(
            catalog_id=d.get("catalog_id", ""),
            name=d.get("name", ""),
            normalized_name=d.get("normalized_name", ""),
            description=d.get("description", ""),
            category=d.get("category", ""),
            normalized_category=d.get("normalized_category", ""),
            source_type=_safe_enum(
                CatalogSourceType,
                d.get("source_type", "unknown"),
                CatalogSourceType.UNKNOWN,
            ),
            documentation_url=d.get("documentation_url"),
            base_url=d.get("base_url"),
            auth_scheme=_safe_enum(
                ApiAuthScheme,
                d.get("auth_scheme", "unknown"),
                ApiAuthScheme.UNKNOWN,
            ),
            auth_raw=d.get("auth_raw"),
            https=_safe_enum(
                HttpsPolicy,
                d.get("https", "unknown"),
                HttpsPolicy.UNKNOWN,
            ),
            cors=_safe_enum(
                CorsPolicy,
                d.get("cors", "unknown"),
                CorsPolicy.UNKNOWN,
            ),
            has_contract=bool(d.get("has_contract", False)),
            contract_url=d.get("contract_url"),
            lifecycle_state=lifecycle,
            provenance=d.get("provenance", {}),
            discovered_at=float(d.get("discovered_at", 0.0)),
            catalog_version=d.get("catalog_version", "22a"),
            tags=list(d.get("tags", [])),
        )

    def __repr__(self) -> str:
        return (
            f"<ApiCatalogRecord id={self.catalog_id!r} name={self.name!r} "
            f"category={self.category!r} state={self.lifecycle_state.value}>"
        )


# =============================================================================
# IngestionReport
# =============================================================================


@dataclass
class IngestionReport:
    """
    Measurable coverage audit from a single catalog ingestion run.

    Returned by CatalogIngestionPipeline.ingest().
    All counts are integers.  All fields have explicit semantics.

    Coverage methodology:
      - source_entry_count: total raw entries found in the source file.
      - parsed_count: entries that produced a valid ApiCatalogRecord.
      - normalized_count: parsed entries after deduplication.
      - duplicate_count: entries merged into an existing record.
      - malformed_count: entries skipped due to unrecoverable parse errors.
      - missing_doc_url_count: normalized entries without documentation_url.
      - missing_base_url_count: normalized entries without base_url.
      - with_auth_metadata_count: normalized entries with auth_scheme != NONE.
      - with_https_metadata_count: normalized entries with https == YES.
      - with_contract_count: entries with has_contract == True (Phase 22A: 0).
      - requiring_future_contract_count: entries needing Phase 22B+ resolution.
      - skipped_entries: list of (index, name, reason) for skipped rows.

    Catalog coverage != Contract coverage != Execution coverage.
    This report measures only CATALOG coverage for Phase 22A.
    """

    source_path:                  str
    source_entry_count:           int           = 0
    parsed_count:                 int           = 0
    normalized_count:             int           = 0
    duplicate_count:              int           = 0
    malformed_count:              int           = 0
    missing_doc_url_count:        int           = 0
    missing_base_url_count:       int           = 0
    with_auth_metadata_count:     int           = 0
    with_https_metadata_count:    int           = 0
    with_contract_count:          int           = 0
    requiring_future_contract_count: int        = 0
    skipped_entries:              List[Dict[str, Any]] = field(default_factory=list)
    ingested_at:                  float         = field(default_factory=time.time)

    def summary(self) -> str:
        """Human-readable ingestion summary."""
        lines = [
            f"Ingestion report — {self.source_path}",
            f"  Source entries:        {self.source_entry_count}",
            f"  Parsed:                {self.parsed_count}",
            f"  Normalized (deduped):  {self.normalized_count}",
            f"  Duplicates merged:     {self.duplicate_count}",
            f"  Malformed/skipped:     {self.malformed_count}",
            f"  Missing doc URL:       {self.missing_doc_url_count}",
            f"  Missing base URL:      {self.missing_base_url_count}",
            f"  With auth metadata:    {self.with_auth_metadata_count}",
            f"  With HTTPS=yes:        {self.with_https_metadata_count}",
            f"  With contract:         {self.with_contract_count}",
            f"  Need future contract:  {self.requiring_future_contract_count}",
        ]
        if self.skipped_entries:
            lines.append(f"  Skipped entry details ({len(self.skipped_entries)}):")
            for entry in self.skipped_entries[:10]:
                lines.append(
                    f"    [{entry.get('index', '?')}] "
                    f"{entry.get('name', '<no name>')!r}: "
                    f"{entry.get('reason', 'unknown')}"
                )
            if len(self.skipped_entries) > 10:
                lines.append(f"    ... and {len(self.skipped_entries) - 10} more")
        lines.append(
            "  NOTE: Catalog coverage != contract coverage != execution coverage."
        )
        return "\n".join(lines)
