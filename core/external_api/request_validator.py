"""
core/external_api/request_validator.py
======================================
NEMO Phase 22D -- API Request Validator

Validates ApiExecutionRequest before network execution:
  - Required fields presence (catalog_id, operation_id, method, path, base_url).
  - Path traversal protections (.., %2e%2e, null bytes).
  - Parameter structure and required path/query parameters against ApiOperation contract.
  - Method compatibility against contract operation.
  - Request body presence and size limits (<= 1MB).
  - Content-Type compatibility against contract declaration.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from core.external_api.contract_models import (
    ApiOperation,
    OperationParameter,
    ParameterLocation,
)
from core.external_api.execution_models import ApiExecutionRequest


# =============================================================================
# Constants & Traversal Patterns
# =============================================================================

MAX_BODY_BYTES: int = 1024 * 1024  # 1 MB
VALID_HTTP_METHODS: Set[str] = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}

_TRAVERSAL_PATTERNS = [
    re.compile(r"\.\."),
    re.compile(r"%2e%2e", re.IGNORECASE),
    re.compile(r"\x00"),
    re.compile(r"%00", re.IGNORECASE),
]

_PATH_VAR_REGEX = re.compile(r"\{([a-zA-Z0-9_\-]+)\}")


# =============================================================================
# Validation Result
# =============================================================================

@dataclass(frozen=True)
class RequestValidationResult:
    """Result of request validation."""

    valid: bool
    error_message: Optional[str] = None
    warnings: List[str] = field(default_factory=list)


# =============================================================================
# ApiRequestValidator
# =============================================================================

class ApiRequestValidator:
    """
    Validates ApiExecutionRequest against static boundary rules and
    Phase 22B ApiOperation contract specifications.
    """

    MAX_BODY_BYTES: int = MAX_BODY_BYTES

    def validate_structure(self, request: ApiExecutionRequest) -> RequestValidationResult:
        """
        Validate static fields and security boundaries of an ApiExecutionRequest.
        Does not require an ApiOperation.
        """
        if not isinstance(request, ApiExecutionRequest):
            return RequestValidationResult(
                valid=False,
                error_message=f"Expected ApiExecutionRequest, got {type(request).__name__}",
            )

        # Check required non-empty string fields
        for field_name, value in [
            ("catalog_id", request.catalog_id),
            ("operation_id", request.operation_id),
            ("method", request.method),
            ("path", request.path),
            ("base_url", request.base_url),
        ]:
            if not value or not isinstance(value, str) or not value.strip():
                return RequestValidationResult(
                    valid=False,
                    error_message=f"Required request field '{field_name}' is empty or missing.",
                )

        # Check HTTP method
        method_upper = request.method.strip().upper()
        if method_upper not in VALID_HTTP_METHODS:
            return RequestValidationResult(
                valid=False,
                error_message=f"Invalid HTTP method '{request.method}'. Supported: {sorted(VALID_HTTP_METHODS)}",
            )

        # Check path traversal in path string
        traversal_err = self._check_path_traversal(request.path, "path")
        if traversal_err:
            return RequestValidationResult(valid=False, error_message=traversal_err)

        # Check path traversal in path_params
        for k, v in request.path_params.items():
            err = self._check_path_traversal(str(k), f"path_params key '{k}'") or self._check_path_traversal(str(v), f"path_params value for '{k}'")
            if err:
                return RequestValidationResult(valid=False, error_message=err)

        # Check path traversal in query_params
        for k, v in request.query_params.items():
            err = self._check_path_traversal(str(k), f"query_params key '{k}'") or self._check_path_traversal(str(v), f"query_params value for '{k}'")
            if err:
                return RequestValidationResult(valid=False, error_message=err)

        # Check body size
        if request.body is not None:
            body_size = self._compute_body_size(request.body)
            if body_size > self.MAX_BODY_BYTES:
                return RequestValidationResult(
                    valid=False,
                    error_message=f"Request body size ({body_size} bytes) exceeds maximum allowed limit ({self.MAX_BODY_BYTES} bytes).",
                )

        return RequestValidationResult(valid=True)

    def validate_against_operation(
        self, request: ApiExecutionRequest, operation: ApiOperation
    ) -> RequestValidationResult:
        """
        Validate request against a resolved ApiOperation contract.
        """
        if not isinstance(operation, ApiOperation):
            return RequestValidationResult(
                valid=False,
                error_message=f"Expected ApiOperation, got {type(operation).__name__}",
            )

        # 1. HTTP method check
        if request.method.strip().lower() != operation.method.strip().lower():
            return RequestValidationResult(
                valid=False,
                error_message=(
                    f"HTTP method mismatch: request specifies '{request.method.upper()}', "
                    f"but contract operation '{operation.operation_id}' requires '{operation.method.upper()}'."
                ),
            )

        warnings: List[str] = []

        # 2. Path template parameters check
        expected_path_vars: Set[str] = set(_PATH_VAR_REGEX.findall(operation.path))
        for p in operation.parameters:
            if p.location == ParameterLocation.PATH or p.required and p.name in expected_path_vars:
                expected_path_vars.add(p.name)

        missing_path_vars = expected_path_vars - set(request.path_params.keys())
        if missing_path_vars:
            return RequestValidationResult(
                valid=False,
                error_message=(
                    f"Missing required path parameter(s) for operation '{operation.operation_id}': "
                    f"{sorted(missing_path_vars)}"
                ),
            )

        for var_name in expected_path_vars:
            val = request.path_params.get(var_name)
            if val is None or str(val).strip() == "":
                return RequestValidationResult(
                    valid=False,
                    error_message=f"Path parameter '{var_name}' must not be empty.",
                )

        # 3. Required query parameters check
        for param in operation.parameters:
            if param.location == ParameterLocation.QUERY and param.required:
                if param.name not in request.query_params:
                    return RequestValidationResult(
                        valid=False,
                        error_message=(
                            f"Missing required query parameter '{param.name}' for "
                            f"operation '{operation.operation_id}'."
                        ),
                    )

        # 4. Request body presence check
        if operation.request_body and operation.request_body.required:
            if request.body is None:
                return RequestValidationResult(
                    valid=False,
                    error_message=f"Operation '{operation.operation_id}' requires a request body, but none was provided.",
                )
            if isinstance(request.body, (str, bytes)) and len(request.body) == 0:
                return RequestValidationResult(
                    valid=False,
                    error_message=f"Operation '{operation.operation_id}' requires a non-empty request body.",
                )

        # 5. Content-Type check if body present and contract specifies content_types
        if request.body is not None and operation.request_body and operation.request_body.content_types:
            declared_types = [t.lower().split(";")[0].strip() for t in operation.request_body.content_types]
            # Case-insensitive header lookup
            req_content_type = None
            for h_name, h_val in request.headers.items():
                if h_name.strip().lower() == "content-type":
                    req_content_type = h_val.lower().split(";")[0].strip()
                    break

            if req_content_type:
                # Check match against declared types or wildcard
                matched = any(
                    dec == "*/*" or dec == req_content_type or dec.endswith("/*") and req_content_type.startswith(dec[:-1])
                    for dec in declared_types
                )
                if not matched:
                    warnings.append(
                        f"Request Content-Type '{req_content_type}' does not strictly match "
                        f"contract declared types: {operation.request_body.content_types}"
                    )
            else:
                warnings.append(
                    "Request body present without explicit Content-Type header. "
                    "Defaulting to application/json."
                )

        return RequestValidationResult(valid=True, warnings=warnings)

    def validate(
        self, request: ApiExecutionRequest, operation: Optional[ApiOperation] = None
    ) -> RequestValidationResult:
        """Run structural validation, and optionally operation validation."""
        struct_res = self.validate_structure(request)
        if not struct_res.valid:
            return struct_res

        if operation is not None:
            op_res = self.validate_against_operation(request, operation)
            if not op_res.valid:
                return op_res
            combined_warnings = list(struct_res.warnings) + list(op_res.warnings)
            return RequestValidationResult(valid=True, warnings=combined_warnings)

        return struct_res

    # -------------------------------------------------------------------------
    # Helper checks
    # -------------------------------------------------------------------------

    def _check_path_traversal(self, text: str, location: str) -> Optional[str]:
        """Check for path traversal sequences in a string."""
        for pat in _TRAVERSAL_PATTERNS:
            if pat.search(text):
                return f"Path traversal or null byte sequence detected in {location}: {text!r}"
        return None

    def _compute_body_size(self, body: Any) -> int:
        """Compute the byte length of the body payload."""
        if isinstance(body, bytes):
            return len(body)
        if isinstance(body, str):
            return len(body.encode("utf-8"))
        try:
            return len(json.dumps(body).encode("utf-8"))
        except (TypeError, ValueError):
            return len(str(body).encode("utf-8"))
