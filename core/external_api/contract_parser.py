"""
core/external_api/contract_parser.py
======================================
NEMO Phase 22B -- API Contract Parser

Parses OpenAPI 3.x and Swagger 2.0 contract documents from local
string or bytes input.  No network requests are made.

Supported formats (verified against available libraries):
  - OpenAPI 3.0.x (JSON or YAML)
  - OpenAPI 3.1.x (JSON or YAML)
  - Swagger 2.0 (JSON or YAML)

Unsupported:
  - RAML
  - API Blueprint
  - GraphQL SDL
  - JSON Schema (standalone)
  - AsyncAPI

Resource limits (defense against adversarial/oversized documents):
  MAX_DOCUMENT_BYTES = 2 MB
  MAX_DEPTH          = 20 levels of nesting
  MAX_OPERATIONS     = 500 per document
  MAX_PARAMETERS     = 100 per operation
  MAX_RESPONSES      = 50 per operation
  MAX_SERVERS        = 20 per document
  MAX_STRING_LEN     = 4096 characters per extracted string field
  MAX_PATH_LEN       = 256 characters

Security invariants:
  - Contract content is UNTRUSTED DATA.
  - Descriptions, summaries, and examples are stored as plain strings.
    They are never evaluated, executed, or passed to shells.
  - eval, exec, and compile are never called on contract data.
  - No network requests are made by this module.
  - No subprocess calls.
  - YAML is parsed with yaml.safe_load only — yaml.unsafe_load is never used.
  - References ($ref) are noted but NOT resolved from the network.
    Only local/intra-document references are partially resolved for
    operation extraction; external URLs in $ref are left unresolved.

HTTP method note:
  HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS = True.
  This parser does NOT classify operations as read-only or write-only
  based on their HTTP method.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    ContractFormat,
    ContractValidationStatus,
    OperationParameter,
    ParameterLocation,
    RequestBodyMeta,
    ResponseMeta,
    SecurityRequirement,
    compute_content_hash,
    make_contract_id,
)

log = logging.getLogger("orbit.external_api.contract_parser")

# =============================================================================
# Resource limits
# =============================================================================

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_DEPTH          = 20
MAX_OPERATIONS     = 500
MAX_PARAMETERS     = 100
MAX_RESPONSES      = 50
MAX_SERVERS        = 20
MAX_STRING_LEN     = 4096
MAX_PATH_LEN       = 256

PARSER_VERSION = "22b.1"


# =============================================================================
# Public entry point
# =============================================================================


class ContractParser:
    """
    Parses OpenAPI 3.x / Swagger 2.x contract documents.

    Usage
    -----
        parser = ContractParser()
        record = parser.parse(content="...", catalog_id="cat_facts_animals",
                              source_path="data/petstore.yaml")

    The returned ApiContractRecord always has a validation_status of at least
    LOADED if content was received, and PARSED or INVALID depending on
    whether the document structure was understood.

    No network requests are made.  Never raises — all errors are captured
    in the returned record's validation_errors list.
    """

    def parse(
        self,
        content: str,
        catalog_id: str = "",
        source_path: str = "inline",
    ) -> ApiContractRecord:
        """
        Parse a contract document from a string.

        Parameters
        ----------
        content : str
            Raw contract text (JSON or YAML).
        catalog_id : str
            Associated Phase 22A catalog_id.  May be empty.
        source_path : str
            Source identifier for provenance (file path or label).

        Returns
        -------
        ApiContractRecord with validation_status set appropriately.
        Never raises.
        """
        t0 = time.perf_counter()
        contract_id = make_contract_id(catalog_id or "uncatalogued", source_path)

        # Baseline record
        record = ApiContractRecord(
            contract_id=contract_id,
            catalog_id=catalog_id,
            source_path=source_path,
            validation_status=ContractValidationStatus.NOT_RESOLVED,
            parser_version=PARSER_VERSION,
            provenance={
                "source_path":  source_path,
                "catalog_id":   catalog_id,
                "parser":       PARSER_VERSION,
                "parsed_at":    t0,
            },
        )

        if not content:
            record.validation_errors.append("Empty content — nothing to parse.")
            record.validation_status = ContractValidationStatus.UNAVAILABLE
            return record

        # Size guard
        raw_bytes = content.encode("utf-8", errors="replace")
        if len(raw_bytes) > MAX_DOCUMENT_BYTES:
            record.validation_errors.append(
                f"Document too large: {len(raw_bytes)} bytes exceeds "
                f"limit of {MAX_DOCUMENT_BYTES} bytes."
            )
            record.validation_status = ContractValidationStatus.INVALID
            return record

        record.content_hash = compute_content_hash(raw_bytes)
        record.validation_status = ContractValidationStatus.LOADED

        # Parse YAML/JSON
        doc, parse_error = _parse_document(content)
        if doc is None:
            record.validation_errors.append(f"Parse error: {parse_error}")
            record.validation_status = ContractValidationStatus.INVALID
            return record

        # Depth guard
        depth = _measure_depth(doc)
        if depth > MAX_DEPTH:
            record.validation_errors.append(
                f"Document nesting depth {depth} exceeds limit {MAX_DEPTH}."
            )
            record.validation_status = ContractValidationStatus.INVALID
            return record

        if not isinstance(doc, dict):
            record.validation_errors.append(
                "Root element must be a JSON/YAML object (dict), "
                f"got {type(doc).__name__}."
            )
            record.validation_status = ContractValidationStatus.INVALID
            return record

        # Detect format
        fmt, fmt_version, fmt_errors = _detect_format(doc)
        record.format = fmt
        record.format_version = fmt_version
        record.validation_errors.extend(fmt_errors)

        if fmt == ContractFormat.UNSUPPORTED:
            record.validation_status = ContractValidationStatus.UNSUPPORTED
            return record

        if fmt == ContractFormat.UNKNOWN:
            record.validation_status = ContractValidationStatus.INVALID
            return record

        record.validation_status = ContractValidationStatus.PARSED

        # Extract info block
        _extract_info(doc, record)

        # Extract servers / base URLs
        _extract_servers(doc, record, fmt)

        # Extract operations
        _extract_operations(doc, record, fmt)

        duration = time.perf_counter() - t0
        record.provenance["parse_duration_s"] = duration
        log.info(
            "[CONTRACT_PARSER] Parsed %r: format=%s ops=%d status=%s (%.3fs)",
            source_path,
            record.format.value,
            len(record.operations),
            record.validation_status.value,
            duration,
        )
        return record

    def parse_file(
        self,
        path: str,
        catalog_id: str = "",
    ) -> ApiContractRecord:
        """
        Parse a contract from a local file path.

        Returns ApiContractRecord with UNAVAILABLE status if the file
        cannot be read.  Never makes a network request.
        """
        from pathlib import Path
        p = Path(path)
        contract_id = make_contract_id(catalog_id or "uncatalogued", path)
        if not p.exists():
            log.warning("[CONTRACT_PARSER] File not found: %s", path)
            return ApiContractRecord(
                contract_id=contract_id,
                catalog_id=catalog_id,
                source_path=path,
                validation_status=ContractValidationStatus.UNAVAILABLE,
                validation_errors=[f"File not found: {path}"],
                parser_version=PARSER_VERSION,
            )
        try:
            content = p.read_text(encoding="utf-8")
        except OSError as exc:
            return ApiContractRecord(
                contract_id=contract_id,
                catalog_id=catalog_id,
                source_path=path,
                validation_status=ContractValidationStatus.UNAVAILABLE,
                validation_errors=[f"Cannot read file {path}: {exc}"],
                parser_version=PARSER_VERSION,
            )
        return self.parse(content=content, catalog_id=catalog_id, source_path=path)


# =============================================================================
# Internal parsing helpers
# =============================================================================


def _parse_document(content: str) -> Tuple[Optional[Any], str]:
    """
    Attempt to parse content as JSON first, then YAML.

    Uses yaml.safe_load — yaml.unsafe_load is never called — for security.
    Returns (parsed_doc, "") on success, (None, error_msg) on failure.
    """
    # Try JSON first (faster, stricter)
    try:
        return json.loads(content), ""
    except json.JSONDecodeError:
        pass

    # Try YAML (safe_load ONLY — never yaml.load)
    try:
        doc = yaml.safe_load(content)
        return doc, ""
    except yaml.YAMLError as exc:
        return None, f"YAML parse error: {exc}"
    except Exception as exc:
        return None, f"Unexpected parse error: {type(exc).__name__}: {exc}"


def _measure_depth(obj: Any, current: int = 0) -> int:
    """
    Measure maximum nesting depth of a parsed JSON/YAML structure.
    Terminates early at MAX_DEPTH + 1 to avoid unbounded recursion.
    """
    if current > MAX_DEPTH + 1:
        return current
    if isinstance(obj, dict):
        if not obj:
            return current
        return max(_measure_depth(v, current + 1) for v in obj.values())
    if isinstance(obj, list):
        if not obj:
            return current
        return max(_measure_depth(v, current + 1) for v in obj)
    return current


def _detect_format(doc: Dict[str, Any]) -> Tuple[ContractFormat, str, List[str]]:
    """
    Detect contract format and version from the root document.

    Returns (ContractFormat, version_string, errors).
    """
    errors: List[str] = []

    # OpenAPI 3.x: must have "openapi" key
    if "openapi" in doc:
        v = str(doc["openapi"]).strip()
        if v.startswith("3."):
            return ContractFormat.OPENAPI_3, v, []
        errors.append(
            f"'openapi' key present but version {v!r} is not supported. "
            "Supported: 3.0.x, 3.1.x."
        )
        return ContractFormat.UNSUPPORTED, v, errors

    # Swagger 2.0: must have "swagger" key
    if "swagger" in doc:
        v = str(doc["swagger"]).strip()
        if v.startswith("2."):
            return ContractFormat.SWAGGER_2, v, []
        errors.append(
            f"'swagger' key present but version {v!r} is not supported. "
            "Supported: 2.0.x."
        )
        return ContractFormat.UNSUPPORTED, v, errors

    errors.append(
        "Cannot determine contract format: neither 'openapi' nor 'swagger' "
        "key found at document root."
    )
    return ContractFormat.UNKNOWN, "", errors


def _safe_str(value: Any, max_len: int = MAX_STRING_LEN) -> str:
    """Coerce to string, truncate, strip. Never evaluates or executes."""
    if value is None:
        return ""
    try:
        s = str(value).strip()
        return s[:max_len] if len(s) > max_len else s
    except Exception:
        return ""


def _extract_info(doc: Dict[str, Any], record: ApiContractRecord) -> None:
    """Extract info block (title, description, version) from the document."""
    info = doc.get("info", {})
    if not isinstance(info, dict):
        record.validation_warnings.append("'info' block is not a dict — skipped.")
        return
    record.api_title       = _safe_str(info.get("title", ""))
    record.api_description = _safe_str(info.get("description", ""))
    record.api_version     = _safe_str(info.get("version", ""))


def _extract_servers(
    doc: Dict[str, Any],
    record: ApiContractRecord,
    fmt: ContractFormat,
) -> None:
    """Extract declared server/base URLs from the document."""
    urls: List[str] = []

    if fmt == ContractFormat.OPENAPI_3:
        servers = doc.get("servers", [])
        if isinstance(servers, list):
            for srv in servers[:MAX_SERVERS]:
                if isinstance(srv, dict):
                    url = _safe_str(srv.get("url", ""))
                    if url:
                        urls.append(url)
    elif fmt == ContractFormat.SWAGGER_2:
        host     = _safe_str(doc.get("host", ""))
        base_path = _safe_str(doc.get("basePath", "/"))
        schemes  = doc.get("schemes", ["https"])
        if not isinstance(schemes, list):
            schemes = ["https"]
        if host:
            for scheme in schemes[:4]:
                if isinstance(scheme, str) and scheme in ("http", "https"):
                    urls.append(f"{scheme}://{host}{base_path}")

    record.server_urls = urls[:MAX_SERVERS]


def _extract_operations(
    doc: Dict[str, Any],
    record: ApiContractRecord,
    fmt: ContractFormat,
) -> None:
    """Extract operations from the paths/components section."""
    paths = doc.get("paths", {})
    if not isinstance(paths, dict):
        record.validation_warnings.append(
            "'paths' block is missing or not a dict — no operations extracted."
        )
        return

    http_methods = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    seen_ids: Set[str] = set()
    op_count = 0

    # Collect global security for Swagger 2
    global_security = _extract_global_security(doc)

    for path_str, path_item in paths.items():
        if op_count >= MAX_OPERATIONS:
            record.validation_warnings.append(
                f"Operation limit ({MAX_OPERATIONS}) reached — "
                f"remaining paths skipped."
            )
            break

        path_str = _safe_str(path_str, MAX_PATH_LEN)
        if not path_str or not isinstance(path_item, dict):
            continue

        # Path-level parameters (shared across methods)
        path_level_params = _extract_parameters(
            path_item.get("parameters", []),
            doc,
            fmt,
        )

        for method, op_def in path_item.items():
            if method.lower() not in http_methods:
                continue
            if not isinstance(op_def, dict):
                continue
            if op_count >= MAX_OPERATIONS:
                break

            op = _extract_single_operation(
                path_str=path_str,
                method=method.lower(),
                op_def=op_def,
                path_params=path_level_params,
                doc=doc,
                fmt=fmt,
                record=record,
                global_security=global_security,
            )

            # Deduplicate by operation_id
            if op.operation_id and op.operation_id in seen_ids:
                record.validation_warnings.append(
                    f"Duplicate operationId {op.operation_id!r} "
                    f"at {method.upper()} {path_str} — skipped."
                )
                continue

            if op.operation_id:
                seen_ids.add(op.operation_id)

            record.operations.append(op)
            op_count += 1

    log.debug(
        "[CONTRACT_PARSER] Extracted %d operations from %r",
        op_count,
        record.source_path,
    )


def _extract_global_security(doc: Dict[str, Any]) -> List[SecurityRequirement]:
    """Extract document-level security declarations."""
    raw = doc.get("security", [])
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw[:20]:
        if isinstance(item, dict):
            for name, scopes in item.items():
                result.append(SecurityRequirement(
                    scheme_name=_safe_str(name),
                    scopes=[_safe_str(s) for s in (scopes or []) if isinstance(s, str)],
                ))
    return result


def _extract_single_operation(
    path_str: str,
    method: str,
    op_def: Dict[str, Any],
    path_params: List[OperationParameter],
    doc: Dict[str, Any],
    fmt: ContractFormat,
    record: ApiContractRecord,
    global_security: List[SecurityRequirement],
) -> ApiOperation:
    """Extract a single ApiOperation from a path+method definition."""
    op_id = _safe_str(op_def.get("operationId", ""))
    if not op_id:
        # Generate synthetic id for unnamed operations
        clean_path = re.sub(r"[^a-z0-9]+", "_", path_str.lower()).strip("_")
        op_id = f"{method}_{clean_path}"[:80]

    # Merge path-level + operation-level parameters
    op_params_raw = op_def.get("parameters", [])
    op_params = _extract_parameters(op_params_raw, doc, fmt)

    # Path-level params take lower priority; op-level override by name+location
    op_param_keys = {(p.name, p.location) for p in op_params}
    merged_params = list(op_params)
    for pp in path_params:
        if (pp.name, pp.location) not in op_param_keys:
            merged_params.append(pp)

    # Request body (OpenAPI 3 only)
    request_body = None
    if fmt == ContractFormat.OPENAPI_3:
        rb_def = op_def.get("requestBody")
        if isinstance(rb_def, dict):
            request_body = _extract_request_body(rb_def)

    # Request body for Swagger 2 (body parameter)
    elif fmt == ContractFormat.SWAGGER_2:
        body_params = [p for p in merged_params if p.location.value == "body"]
        if body_params:
            bp = body_params[0]
            request_body = RequestBodyMeta(
                required=bp.required,
                description=bp.description,
                content_types=["application/json"],
                schema_raw=bp.schema_raw or "",
            )
            merged_params = [p for p in merged_params if p.location.value != "body"]

    # Responses
    responses = _extract_responses(op_def.get("responses", {}))

    # Security (operation-level overrides global)
    sec_raw = op_def.get("security")
    if sec_raw is not None and isinstance(sec_raw, list):
        security = _parse_security_list(sec_raw)
    else:
        security = list(global_security)

    tags = []
    raw_tags = op_def.get("tags", [])
    if isinstance(raw_tags, list):
        tags = [_safe_str(t) for t in raw_tags[:20] if t]

    return ApiOperation(
        operation_id=op_id,
        catalog_id=record.catalog_id,
        contract_id=record.contract_id,
        method=method,
        path=path_str,
        summary=_safe_str(op_def.get("summary", "")),
        description=_safe_str(op_def.get("description", "")),
        tags=tags,
        parameters=merged_params[:MAX_PARAMETERS],
        request_body=request_body,
        responses=responses[:MAX_RESPONSES],
        security=security,
        deprecated=bool(op_def.get("deprecated", False)),
        provenance={"source_path": record.source_path, "method": method, "path": path_str},
    )


def _extract_parameters(
    raw_params: Any,
    doc: Dict[str, Any],
    fmt: ContractFormat,
) -> List[OperationParameter]:
    """Extract OperationParameter list from raw OpenAPI/Swagger parameters array."""
    if not isinstance(raw_params, list):
        return []
    result = []
    for raw in raw_params[:MAX_PARAMETERS]:
        if not isinstance(raw, dict):
            continue
        # Resolve $ref (intra-document only, one level)
        raw = _resolve_ref_shallow(raw, doc)
        if raw is None:
            continue

        loc_str = _safe_str(raw.get("in", "unknown")).lower()
        # Swagger 2 has "body" as a parameter location
        if loc_str == "body":
            try:
                loc = ParameterLocation("body")
            except ValueError:
                loc = ParameterLocation.UNKNOWN
        else:
            try:
                loc = ParameterLocation(loc_str)
            except ValueError:
                loc = ParameterLocation.UNKNOWN

        schema = raw.get("schema", {})
        if not isinstance(schema, dict):
            schema = {}
        schema_type = _safe_str(schema.get("type", raw.get("type", "")))

        result.append(OperationParameter(
            name=_safe_str(raw.get("name", "")),
            location=loc,
            required=bool(raw.get("required", False)),
            description=_safe_str(raw.get("description", "")),
            schema_type=schema_type or None,
            schema_raw=_summarise_schema(schema)[:200] or None,
            example=_safe_str(raw.get("example", ""))[:200] or None,
        ))
    return result


def _extract_request_body(rb_def: Dict[str, Any]) -> RequestBodyMeta:
    """Extract RequestBodyMeta from an OpenAPI 3 requestBody object."""
    content = rb_def.get("content", {})
    content_types = []
    schema_raw = ""
    if isinstance(content, dict):
        content_types = list(content.keys())[:20]
        # Grab schema from first content type
        for ct_def in content.values():
            if isinstance(ct_def, dict):
                schema = ct_def.get("schema", {})
                schema_raw = _summarise_schema(schema)[:500]
                break

    return RequestBodyMeta(
        required=bool(rb_def.get("required", False)),
        description=_safe_str(rb_def.get("description", "")),
        content_types=content_types,
        schema_raw=schema_raw,
    )


def _extract_responses(resp_def: Any) -> List[ResponseMeta]:
    """Extract ResponseMeta list from an operation's responses dict."""
    if not isinstance(resp_def, dict):
        return []
    result = []
    for status_code, resp in resp_def.items():
        if len(result) >= MAX_RESPONSES:
            break
        if not isinstance(resp, dict):
            continue
        content = resp.get("content", {})
        content_types = []
        schema_raw = ""
        if isinstance(content, dict):
            content_types = list(content.keys())[:10]
            for ct_def in content.values():
                if isinstance(ct_def, dict):
                    schema_raw = _summarise_schema(ct_def.get("schema", {}))[:300]
                    break
        result.append(ResponseMeta(
            status_code=_safe_str(status_code),
            description=_safe_str(resp.get("description", "")),
            content_types=content_types,
            schema_raw=schema_raw,
        ))
    return result


def _parse_security_list(raw: List[Any]) -> List[SecurityRequirement]:
    """Parse a security array (operation or global level)."""
    result = []
    for item in raw[:20]:
        if isinstance(item, dict):
            for name, scopes in item.items():
                result.append(SecurityRequirement(
                    scheme_name=_safe_str(name),
                    scopes=[_safe_str(s) for s in (scopes or []) if isinstance(s, str)],
                ))
    return result


def _resolve_ref_shallow(obj: Dict[str, Any], doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Attempt to resolve a single $ref within the same document (one level).

    Only resolves local refs of the form "#/components/..." or "#/definitions/...".
    External URL refs are intentionally left unresolved (no network access).
    Returns None if the ref cannot be resolved locally.
    """
    if "$ref" not in obj:
        return obj
    ref = obj["$ref"]
    if not isinstance(ref, str) or not ref.startswith("#/"):
        # External ref — do NOT resolve (would require network)
        return None
    parts = ref[2:].split("/")
    node = doc
    for part in parts:
        if not isinstance(node, dict):
            return None
        node = node.get(part)
        if node is None:
            return None
    if isinstance(node, dict):
        return node
    return None


def _summarise_schema(schema: Any) -> str:
    """
    Return a compact, safe string summary of a schema object.
    Never executes embedded content.
    """
    if not isinstance(schema, dict):
        return ""
    parts = []
    if "type" in schema:
        parts.append(f"type={schema['type']!r}")
    if "format" in schema:
        parts.append(f"format={schema['format']!r}")
    if "properties" in schema and isinstance(schema["properties"], dict):
        keys = list(schema["properties"].keys())[:10]
        parts.append(f"props=[{', '.join(_safe_str(k) for k in keys)}]")
    if "items" in schema:
        parts.append("array")
    if "enum" in schema:
        enum_vals = schema["enum"]
        if isinstance(enum_vals, list):
            parts.append(f"enum={enum_vals[:5]!r}")
    return "{" + ", ".join(parts) + "}"
