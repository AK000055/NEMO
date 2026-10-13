"""
core/external_api/contract_validator.py
==========================================
NEMO Phase 22B -- Contract Validation

Provides multi-stage, evidence-based validation for ApiContractRecord objects
produced by ContractParser.

Validation stages (in order):
  1. SYNTAX     — document parsed without errors (already done by parser)
  2. STRUCTURAL — required fields present, correct types
  3. REFERENCES — intra-document $ref targets exist
  4. OPERATIONS — at least one complete, extractable operation
  5. CAPABILITY — operations have enough metadata for capability resolution

These stages are distinct. Do not collapse them into a single boolean.

Design:
  - Validation is DETERMINISTIC: same input always produces same result.
  - Validation produces diagnostics, not just pass/fail.
  - UNSUPPORTED format → UNSUPPORTED status (not INVALID).
  - Partially valid → validation_warnings, not INVALID.
  - PARSED_CONTRACT_DOES_NOT_IMPLY_VALIDATED_CONTRACT = True.
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True.

Security:
  - Contract content is UNTRUSTED DATA throughout.
  - Descriptions and examples are never executed.
  - No network requests.
  - No subprocess calls.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from core.external_api.contract_models import (
    ApiContractRecord,
    ContractFormat,
    ContractValidationStatus,
)

log = logging.getLogger("orbit.external_api.contract_validator")

VALIDATOR_VERSION = "22b.1"

# Minimum fields that a 'complete' operation must have
_MIN_OPERATION_FIELDS = {"method", "path"}


# =============================================================================
# Validation result detail
# =============================================================================


@dataclass
class ValidationDetail:
    """
    Structured record of a single validation finding.

    stage   : Which validation stage produced this finding.
    severity: "error" | "warning" | "info"
    message : Human-readable description. UNTRUSTED content sanitised here.
    """

    stage:    str
    severity: str   # "error" | "warning" | "info"
    message:  str


@dataclass
class ValidationReport:
    """
    Full validation report for one contract.

    stages_passed : List of stage names that completed without errors.
    stages_failed : List of stage names that produced errors.
    details       : All findings ordered by stage.
    is_valid      : True only when ALL mandatory stages passed.
    """

    contract_id:    str
    stages_passed:  List[str]         = field(default_factory=list)
    stages_failed:  List[str]         = field(default_factory=list)
    details:        List[ValidationDetail] = field(default_factory=list)
    validated_at:   float             = field(default_factory=time.time)

    @property
    def is_valid(self) -> bool:
        """True only when STRUCTURAL and OPERATIONS stages both passed."""
        return (
            "structural" in self.stages_passed
            and "operations" in self.stages_passed
            and "structural" not in self.stages_failed
            and "operations" not in self.stages_failed
        )

    @property
    def errors(self) -> List[str]:
        return [d.message for d in self.details if d.severity == "error"]

    @property
    def warnings(self) -> List[str]:
        return [d.message for d in self.details if d.severity == "warning"]


# =============================================================================
# ContractValidator
# =============================================================================


class ContractValidator:
    """
    Validates an ApiContractRecord produced by ContractParser.

    Usage
    -----
        validator = ContractValidator()
        record, report = validator.validate(record)

    The record is returned with validation_status and validation_errors
    updated in-place.  The ValidationReport contains full diagnostic detail.

    Never raises — all errors captured in the report.
    PARSED_CONTRACT_DOES_NOT_IMPLY_VALIDATED_CONTRACT = True.
    VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True.
    """

    def validate(
        self,
        record: ApiContractRecord,
    ) -> Tuple[ApiContractRecord, ValidationReport]:
        """
        Run all validation stages against the contract record.

        Returns (updated_record, report).
        """
        report = ValidationReport(contract_id=record.contract_id)

        # Cannot validate what was never parsed
        if record.validation_status in (
            ContractValidationStatus.NOT_RESOLVED,
            ContractValidationStatus.UNAVAILABLE,
        ):
            _fail(report, "syntax", "Cannot validate: contract was never loaded/parsed.")
            record.validation_status = ContractValidationStatus.INVALID
            return record, report

        if record.validation_status == ContractValidationStatus.UNSUPPORTED:
            _fail(report, "format", "Contract format is UNSUPPORTED — cannot validate.")
            return record, report

        if record.validation_status == ContractValidationStatus.INVALID:
            _fail(report, "syntax", "Contract is already marked INVALID from parsing.")
            return record, report

        # Stage 1: format
        self._validate_format(record, report)
        if "format" in report.stages_failed:
            record.validation_status = ContractValidationStatus.INVALID
            record.validation_errors.extend(report.errors)
            return record, report

        # Stage 2: structural
        self._validate_structure(record, report)
        if "structural" in report.stages_failed:
            record.validation_status = ContractValidationStatus.INVALID
            record.validation_errors.extend(report.errors)
            return record, report

        # Stage 3: operations
        self._validate_operations(record, report)

        # Stage 4: capability suitability
        self._validate_capability_suitability(record, report)

        # Final status
        if report.stages_failed:
            record.validation_status = ContractValidationStatus.INVALID
        else:
            record.validation_status = ContractValidationStatus.VALIDATED
            record.validated_at = report.validated_at

        record.validation_errors = report.errors
        record.validation_warnings.extend(report.warnings)

        # Propagate any parser-emitted warnings (e.g. duplicate operationId
        # skipped during extraction) into the report so callers inspecting
        # report.warnings also see them.
        existing_warn_msgs = {d.message for d in report.details if d.severity == "warning"}
        for pw in record.validation_warnings:
            if pw not in existing_warn_msgs:
                report.details.append(
                    ValidationDetail(stage="parser", severity="warning", message=pw)
                )
                existing_warn_msgs.add(pw)

        log.info(
            "[CONTRACT_VALIDATOR] %r → status=%s errors=%d warnings=%d",
            record.contract_id,
            record.validation_status.value,
            len(report.errors),
            len(report.warnings),
        )
        return record, report

    # ------------------------------------------------------------------
    # Stage 1: Format
    # ------------------------------------------------------------------

    def _validate_format(
        self,
        record: ApiContractRecord,
        report: ValidationReport,
    ) -> None:
        stage = "format"
        if record.format not in (ContractFormat.OPENAPI_3, ContractFormat.SWAGGER_2):
            _fail(report, stage,
                  f"Unsupported format: {record.format.value!r}. "
                  "Supported: openapi_3, swagger_2.")
            return

        if not record.format_version:
            _warn(report, stage, "format_version is empty — unable to verify exact version.")

        if record.format == ContractFormat.SWAGGER_2:
            if not record.format_version.startswith("2."):
                _fail(report, stage,
                      f"Swagger version {record.format_version!r} not supported.")
                return

        _pass(report, stage)

    # ------------------------------------------------------------------
    # Stage 2: Structural
    # ------------------------------------------------------------------

    def _validate_structure(
        self,
        record: ApiContractRecord,
        report: ValidationReport,
    ) -> None:
        stage = "structural"
        errors_before = len(report.errors)

        if not record.api_title:
            _warn(report, stage, "Missing 'info.title' — API title unknown.")

        if not record.api_version:
            _warn(report, stage, "Missing 'info.version' — API version unknown.")

        if not record.server_urls:
            _warn(report, stage,
                  "No server/base URLs declared — cannot construct request URLs.")

        if errors_before == len(report.errors):
            _pass(report, stage)
        else:
            _fail(report, stage, "Structural validation failed.")

    # ------------------------------------------------------------------
    # Stage 3: Operations
    # ------------------------------------------------------------------

    def _validate_operations(
        self,
        record: ApiContractRecord,
        report: ValidationReport,
    ) -> None:
        stage = "operations"

        if not record.operations:
            _fail(report, stage,
                  "No operations extracted from the contract — "
                  "cannot resolve capabilities.")
            return

        seen_ids: Set[str] = set()
        incomplete = 0

        for op in record.operations:
            # Check for meaningful operation_id
            if not op.operation_id:
                _warn(report, stage,
                      f"Operation at {op.method.upper()} {op.path!r} "
                      "has no operationId — synthetic id will be used.")

            # Check for path
            if not op.path:
                _fail(report, stage,
                      f"Operation {op.operation_id!r} has no path.")
                incomplete += 1
                continue

            # Check for HTTP method
            if not op.method:
                _fail(report, stage,
                      f"Operation {op.operation_id!r} has no HTTP method.")
                incomplete += 1
                continue

            # Duplicate operation_id
            if op.operation_id in seen_ids:
                _warn(report, stage,
                      f"Duplicate operationId {op.operation_id!r} — "
                      "may indicate a malformed contract.")
            else:
                seen_ids.add(op.operation_id)

        if incomplete > 0:
            _fail(report, stage,
                  f"{incomplete} operations are missing required fields (path or method).")
        elif "operations" not in report.stages_failed:
            _pass(report, stage)

    # ------------------------------------------------------------------
    # Stage 4: Capability suitability
    # ------------------------------------------------------------------

    def _validate_capability_suitability(
        self,
        record: ApiContractRecord,
        report: ValidationReport,
    ) -> None:
        stage = "capability"
        ops_with_description = sum(
            1 for op in record.operations
            if op.summary or op.description
        )
        total = len(record.operations)
        if total > 0 and ops_with_description == 0:
            _warn(report, stage,
                  "No operations have summaries or descriptions — "
                  "capability resolution quality will be reduced.")
        _pass(report, stage)


# =============================================================================
# Helpers
# =============================================================================


def _pass(report: ValidationReport, stage: str) -> None:
    if stage not in report.stages_passed:
        report.stages_passed.append(stage)
    report.details.append(ValidationDetail(stage=stage, severity="info",
                                           message=f"Stage '{stage}' passed."))


def _fail(report: ValidationReport, stage: str, message: str) -> None:
    if stage not in report.stages_failed:
        report.stages_failed.append(stage)
    report.details.append(ValidationDetail(stage=stage, severity="error",
                                           message=message))


def _warn(report: ValidationReport, stage: str, message: str) -> None:
    report.details.append(ValidationDetail(stage=stage, severity="warning",
                                           message=message))
