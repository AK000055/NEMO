"""
core/external_api/contract_models.py
======================================
NEMO Phase 22B -- External API Contract & Capability Resolution: Domain Models

Defines contract-layer domain objects, completely separate from the Phase 22A
catalog layer.  Integration is by catalog_id reference only — no inheritance
from ApiCatalogRecord.

Architecture:
  - ApiContractRecord  : normalized, source-agnostic contract representation.
  - ApiOperation       : a single extracted operation from a contract.
  - OperationParameter : a parameter declared on an operation.
  - RequestBodyMeta    : request body metadata extracted from the contract.
  - ResponseMeta       : response definition metadata.
  - SecurityRequirement: declared auth/security requirement on an operation.
  - ContractValidationStatus: multi-stage validation state enum.
  - ContractFormat     : contract document format enum.
  - CapabilityResolutionResult: result of a capability resolver query.
  - CapabilityCandidate: a single ranked candidate from resolution.

Design invariants:
  - All text from contract documents is UNTRUSTED DATA.
    It is stored as strings for human review, never executed.
  - Missing information is None or UNKNOWN — never invented.
  - ContractValidationStatus is independent of CatalogLifecycleState.
    A contract advances its own validation state; the catalog record
    is updated separately through ApiCatalogRegistry.
  - HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS = True.
    No field auto-classifies an operation as read-only or write-only
    based on HTTP method alone.
  - PARSED_CONTRACT_DOES_NOT_IMPLY_VALIDATED_CONTRACT = True.
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True.
  - CAPABILITY_MATCH_DOES_NOT_IMPLY_EXECUTABILITY = True.

Security:
  - No network requests in this module.
  - No subprocess calls.
  - No dynamic execution: eval, exec are never invoked.
  - No credential storage.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# Enumerations
# =============================================================================


class ContractFormat(str, Enum):
    """Format of the contract document."""

    OPENAPI_3   = "openapi_3"    # OpenAPI 3.0.x or 3.1.x
    SWAGGER_2   = "swagger_2"    # Swagger / OpenAPI 2.0
    UNKNOWN     = "unknown"      # Format not recognised
    UNSUPPORTED = "unsupported"  # Recognised but not supported by parser


class ContractValidationStatus(str, Enum):
    """
    Multi-stage validation status of a contract.

    NOT_RESOLVED  : No contract source has been attempted yet.
    LOADED        : Raw bytes/text obtained from source.
    PARSED        : Document parsed into a structured dict.
    VALIDATED     : Structure, references, and operations verified.
    INVALID       : Syntax or structure error detected.
    UNSUPPORTED   : Format recognised but not supported.
    UNAVAILABLE   : Source was unreachable or returned no content.

    These states are independent of CatalogLifecycleState.
    A VALIDATED contract does not imply authorization.
    """

    NOT_RESOLVED = "not_resolved"
    LOADED       = "loaded"
    PARSED       = "parsed"
    VALIDATED    = "validated"
    INVALID      = "invalid"
    UNSUPPORTED  = "unsupported"
    UNAVAILABLE  = "unavailable"


class ParameterLocation(str, Enum):
    """Where a parameter appears in the HTTP request."""

    PATH    = "path"
    QUERY   = "query"
    HEADER  = "header"
    COOKIE  = "cookie"
    UNKNOWN = "unknown"


class MatchConfidence(str, Enum):
    """Confidence level for a capability resolution match."""

    EXACT       = "exact"       # Exact name/id match
    HIGH        = "high"        # Strong keyword/title match
    MEDIUM      = "medium"      # Partial keyword match
    LOW         = "low"         # Fuzzy/description match
    INSUFFICIENT = "insufficient"  # Evidence too weak to recommend
    NONE        = "none"        # No match found


# =============================================================================
# Parameter and request/response metadata
# =============================================================================


@dataclass
class OperationParameter:
    """
    A parameter declared on an API operation.

    All text content is treated as UNTRUSTED DATA — stored, never executed.
    """

    name:        str
    location:    ParameterLocation  = ParameterLocation.UNKNOWN
    required:    bool               = False
    description: str                = ""
    schema_type: Optional[str]      = None   # e.g. "string", "integer"
    schema_raw:  Optional[str]      = None   # truncated raw schema summary
    example:     Optional[str]      = None   # stored as string, never executed

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name":        self.name,
            "location":    self.location.value,
            "required":    self.required,
            "description": self.description,
            "schema_type": self.schema_type,
            "schema_raw":  self.schema_raw,
            "example":     self.example,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "OperationParameter":
        loc = d.get("location", "unknown")
        try:
            loc_enum = ParameterLocation(loc)
        except ValueError:
            loc_enum = ParameterLocation.UNKNOWN
        return cls(
            name=d.get("name", ""),
            location=loc_enum,
            required=bool(d.get("required", False)),
            description=d.get("description", ""),
            schema_type=d.get("schema_type"),
            schema_raw=d.get("schema_raw"),
            example=d.get("example"),
        )


@dataclass
class RequestBodyMeta:
    """
    Request body metadata extracted from a contract.
    Content is UNTRUSTED — stored as strings, never executed.
    """

    required:      bool       = False
    content_types: List[str]  = field(default_factory=list)
    description:   str        = ""
    schema_raw:    str        = ""  # truncated schema summary

    def to_dict(self) -> Dict[str, Any]:
        return {
            "required":      self.required,
            "content_types": self.content_types,
            "description":   self.description,
            "schema_raw":    self.schema_raw,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RequestBodyMeta":
        return cls(
            required=bool(d.get("required", False)),
            content_types=list(d.get("content_types", [])),
            description=d.get("description", ""),
            schema_raw=d.get("schema_raw", ""),
        )


@dataclass
class ResponseMeta:
    """
    Response definition metadata from a contract operation.
    Content is UNTRUSTED — stored as strings, never executed.
    """

    status_code:   str        = ""
    description:   str        = ""
    content_types: List[str]  = field(default_factory=list)
    schema_raw:    str        = ""  # truncated schema summary

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status_code":   self.status_code,
            "description":   self.description,
            "content_types": self.content_types,
            "schema_raw":    self.schema_raw,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ResponseMeta":
        return cls(
            status_code=d.get("status_code", ""),
            description=d.get("description", ""),
            content_types=list(d.get("content_types", [])),
            schema_raw=d.get("schema_raw", ""),
        )


@dataclass
class SecurityRequirement:
    """
    Declared security/authentication requirement from a contract.

    This is a declaration from the contract document.
    It does NOT imply credentials exist or have been resolved.
    """

    scheme_name:  str       = ""     # e.g. "ApiKeyAuth", "OAuth2"
    scopes:       List[str] = field(default_factory=list)
    description:  str       = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scheme_name": self.scheme_name,
            "scopes":      self.scopes,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SecurityRequirement":
        return cls(
            scheme_name=d.get("scheme_name", ""),
            scopes=list(d.get("scopes", [])),
            description=d.get("description", ""),
        )


# =============================================================================
# ApiOperation
# =============================================================================


@dataclass
class ApiOperation:
    """
    A single extracted operation from a validated API contract.

    All description text is UNTRUSTED DATA — stored for review, never executed.
    HTTP method alone does NOT determine side-effect classification.

    Fields
    ------
    operation_id : str
        Declared operationId from the contract.  Empty if not declared.
    catalog_id : str
        Parent ApiCatalogRecord.catalog_id — the association key.
    contract_id : str
        Parent ApiContractRecord.contract_id.
    method : str
        HTTP method (lowercase): get, post, put, patch, delete, etc.
        NOT authoritative for side-effect classification.
    path : str
        Relative path template (e.g. "/pets/{petId}").
        Stored as-is from the contract.  Never executed.
    summary : str
        Operation summary from contract.  UNTRUSTED.
    description : str
        Operation description from contract.  UNTRUSTED.
    tags : List[str]
        Tags declared in the contract.
    parameters : List[OperationParameter]
        Declared parameters.
    request_body : Optional[RequestBodyMeta]
        Request body metadata, if declared.
    responses : List[ResponseMeta]
        Declared response definitions.
    security : List[SecurityRequirement]
        Declared security requirements.  Metadata only — not resolved.
    deprecated : bool
        Whether the contract marks this operation as deprecated.
    provenance : Dict[str, Any]
        Traceability information (source, path offset, etc.).
    """

    operation_id:  str
    catalog_id:    str
    contract_id:   str
    method:        str                      = ""
    path:          str                      = ""
    summary:       str                      = ""
    description:   str                      = ""
    tags:          List[str]                = field(default_factory=list)
    parameters:    List[OperationParameter] = field(default_factory=list)
    request_body:  Optional[RequestBodyMeta]= None
    responses:     List[ResponseMeta]       = field(default_factory=list)
    security:      List[SecurityRequirement]= field(default_factory=list)
    deprecated:    bool                     = False
    provenance:    Dict[str, Any]           = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "catalog_id":   self.catalog_id,
            "contract_id":  self.contract_id,
            "method":       self.method,
            "path":         self.path,
            "summary":      self.summary,
            "description":  self.description,
            "tags":         self.tags,
            "parameters":   [p.to_dict() for p in self.parameters],
            "request_body": self.request_body.to_dict() if self.request_body else None,
            "responses":    [r.to_dict() for r in self.responses],
            "security":     [s.to_dict() for s in self.security],
            "deprecated":   self.deprecated,
            "provenance":   self.provenance,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ApiOperation":
        rb_raw = d.get("request_body")
        return cls(
            operation_id=d.get("operation_id", ""),
            catalog_id=d.get("catalog_id", ""),
            contract_id=d.get("contract_id", ""),
            method=d.get("method", ""),
            path=d.get("path", ""),
            summary=d.get("summary", ""),
            description=d.get("description", ""),
            tags=list(d.get("tags", [])),
            parameters=[OperationParameter.from_dict(p) for p in d.get("parameters", [])],
            request_body=RequestBodyMeta.from_dict(rb_raw) if rb_raw else None,
            responses=[ResponseMeta.from_dict(r) for r in d.get("responses", [])],
            security=[SecurityRequirement.from_dict(s) for s in d.get("security", [])],
            deprecated=bool(d.get("deprecated", False)),
            provenance=d.get("provenance", {}),
        )

    def __repr__(self) -> str:
        return (
            f"<ApiOperation {self.method.upper()} {self.path!r} "
            f"id={self.operation_id!r} catalog={self.catalog_id!r}>"
        )


# =============================================================================
# ApiContractRecord
# =============================================================================


@dataclass
class ApiContractRecord:
    """
    Normalized contract-layer record for a validated API contract.

    Completely separate from ApiCatalogRecord — linked by catalog_id only.

    Fields
    ------
    contract_id : str
        Stable unique identifier derived from catalog_id + source.
    catalog_id : str
        Associated ApiCatalogRecord.catalog_id (may be empty for
        uncatalogued contracts).
    source_path : str
        File path or source identifier from which this contract was loaded.
    format : ContractFormat
        Detected document format.
    format_version : str
        Declared version string from document (e.g. "3.0.1").
    api_title : str
        API title from contract.  UNTRUSTED — stored, never executed.
    api_description : str
        API description from contract.  UNTRUSTED.
    api_version : str
        API version string declared in the contract info block.
    server_urls : List[str]
        Declared server/base URLs.  Stored as strings — not fetched.
    operations : List[ApiOperation]
        Extracted operations from the contract.
    validation_status : ContractValidationStatus
        Multi-stage validation state.
    validation_errors : List[str]
        Human-readable validation error messages.
    validation_warnings : List[str]
        Non-fatal warnings from parsing/validation.
    content_hash : Optional[str]
        SHA-256 hex digest of the raw contract bytes.
    loaded_at : float
        Unix timestamp when contract was first loaded.
    validated_at : Optional[float]
        Unix timestamp of most recent validation pass.
    parser_version : str
        Version string of the parser that produced this record.
    provenance : Dict[str, Any]
        Source metadata for auditability.
    """

    contract_id:          str
    catalog_id:           str
    source_path:          str                       = ""
    format:               ContractFormat            = ContractFormat.UNKNOWN
    format_version:       str                       = ""
    api_title:            str                       = ""
    api_description:      str                       = ""
    api_version:          str                       = ""
    server_urls:          List[str]                 = field(default_factory=list)
    operations:           List[ApiOperation]        = field(default_factory=list)
    validation_status:    ContractValidationStatus  = ContractValidationStatus.NOT_RESOLVED
    validation_errors:    List[str]                 = field(default_factory=list)
    validation_warnings:  List[str]                 = field(default_factory=list)
    content_hash:         Optional[str]             = None
    loaded_at:            float                     = field(default_factory=time.time)
    validated_at:         Optional[float]           = None
    parser_version:       str                       = "22b"
    provenance:           Dict[str, Any]            = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Convenience predicates
    # ------------------------------------------------------------------

    def is_validated(self) -> bool:
        """True only when validation_status is VALIDATED."""
        return self.validation_status == ContractValidationStatus.VALIDATED

    def has_operations(self) -> bool:
        return len(self.operations) > 0

    def operation_count(self) -> int:
        return len(self.operations)

    def operations_by_method(self, method: str) -> List[ApiOperation]:
        """Return operations with the given HTTP method (case-insensitive)."""
        m = method.lower().strip()
        return [op for op in self.operations if op.method.lower() == m]

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_id":         self.contract_id,
            "catalog_id":          self.catalog_id,
            "source_path":         self.source_path,
            "format":              self.format.value,
            "format_version":      self.format_version,
            "api_title":           self.api_title,
            "api_description":     self.api_description,
            "api_version":         self.api_version,
            "server_urls":         self.server_urls,
            "operations":          [op.to_dict() for op in self.operations],
            "validation_status":   self.validation_status.value,
            "validation_errors":   self.validation_errors,
            "validation_warnings": self.validation_warnings,
            "content_hash":        self.content_hash,
            "loaded_at":           self.loaded_at,
            "validated_at":        self.validated_at,
            "parser_version":      self.parser_version,
            "provenance":          self.provenance,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ApiContractRecord":
        def _safe_fmt(v: str) -> ContractFormat:
            try:
                return ContractFormat(v)
            except ValueError:
                return ContractFormat.UNKNOWN

        def _safe_status(v: str) -> ContractValidationStatus:
            try:
                return ContractValidationStatus(v)
            except ValueError:
                return ContractValidationStatus.NOT_RESOLVED

        return cls(
            contract_id=d.get("contract_id", ""),
            catalog_id=d.get("catalog_id", ""),
            source_path=d.get("source_path", ""),
            format=_safe_fmt(d.get("format", "unknown")),
            format_version=d.get("format_version", ""),
            api_title=d.get("api_title", ""),
            api_description=d.get("api_description", ""),
            api_version=d.get("api_version", ""),
            server_urls=list(d.get("server_urls", [])),
            operations=[ApiOperation.from_dict(op) for op in d.get("operations", [])],
            validation_status=_safe_status(d.get("validation_status", "not_resolved")),
            validation_errors=list(d.get("validation_errors", [])),
            validation_warnings=list(d.get("validation_warnings", [])),
            content_hash=d.get("content_hash"),
            loaded_at=float(d.get("loaded_at", 0.0)),
            validated_at=d.get("validated_at"),
            parser_version=d.get("parser_version", "22b"),
            provenance=d.get("provenance", {}),
        )

    def __repr__(self) -> str:
        return (
            f"<ApiContractRecord id={self.contract_id!r} "
            f"catalog={self.catalog_id!r} "
            f"format={self.format.value} "
            f"status={self.validation_status.value} "
            f"ops={len(self.operations)}>"
        )


# =============================================================================
# Capability resolution result
# =============================================================================


@dataclass
class CapabilityCandidate:
    """
    A single ranked candidate from capability resolution.

    IMPORTANT DISCLAIMER:
      A match here is a CANDIDATE, not proof that the API:
        - Is executable.
        - Is available.
        - Is authorized.
        - Has been tested.
        - Will perform correctly.

    CAPABILITY_MATCH_DOES_NOT_IMPLY_EXECUTABILITY = True.
    """

    operation:       ApiOperation
    contract:        ApiContractRecord
    score:           float          = 0.0     # 0.0–1.0 relevance score
    confidence:      MatchConfidence = MatchConfidence.NONE
    match_evidence:  List[str]      = field(default_factory=list)
    is_exact:        bool           = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation":      self.operation.to_dict(),
            "contract_id":    self.contract.contract_id,
            "catalog_id":     self.contract.catalog_id,
            "score":          self.score,
            "confidence":     self.confidence.value,
            "match_evidence": self.match_evidence,
            "is_exact":       self.is_exact,
        }

    def __repr__(self) -> str:
        return (
            f"<CapabilityCandidate op={self.operation.operation_id!r} "
            f"score={self.score:.2f} confidence={self.confidence.value}>"
        )


@dataclass
class CapabilityResolutionResult:
    """
    Result of a capability resolver query.

    Candidates are sorted by score descending.
    Ambiguity is explicit when multiple candidates have similar scores.
    Insufficient evidence is reported explicitly — never substituted with guesses.

    VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True.
    """

    query:              str
    candidates:         List[CapabilityCandidate]  = field(default_factory=list)
    is_ambiguous:       bool                       = False
    insufficient_evidence: bool                    = False
    resolution_notes:   List[str]                  = field(default_factory=list)
    resolved_at:        float                      = field(default_factory=time.time)

    @property
    def best(self) -> Optional[CapabilityCandidate]:
        """Return the highest-ranked candidate, or None."""
        return self.candidates[0] if self.candidates else None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query":                self.query,
            "candidates":           [c.to_dict() for c in self.candidates],
            "is_ambiguous":         self.is_ambiguous,
            "insufficient_evidence": self.insufficient_evidence,
            "resolution_notes":     self.resolution_notes,
            "resolved_at":          self.resolved_at,
        }

    def __repr__(self) -> str:
        return (
            f"<CapabilityResolutionResult query={self.query!r} "
            f"candidates={len(self.candidates)} "
            f"ambiguous={self.is_ambiguous}>"
        )


# =============================================================================
# Utility
# =============================================================================


def compute_content_hash(content: bytes) -> str:
    """Return the SHA-256 hex digest of raw contract bytes."""
    return hashlib.sha256(content).hexdigest()


def make_contract_id(catalog_id: str, source_path: str) -> str:
    """
    Create a stable contract_id from catalog_id + source_path.

    Result: "contract_<catalog_id>_<source_slug>"
    """
    import re
    slug = re.sub(r"[^a-z0-9]+", "_", source_path.lower()).strip("_")[:40]
    base = re.sub(r"[^a-z0-9_]+", "_", catalog_id.lower()).strip("_")
    return f"contract_{base}_{slug}" if slug else f"contract_{base}"
