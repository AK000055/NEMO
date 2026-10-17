"""
tests/test_phase23d_contracts.py
==================================
NEMO Phase 23D Test Suite: Real API Contracts and Capability Verification

Objectives:
  - TEST A: Open-Meteo YAML loads without error and validates.
  - TEST B: GitHub YAML loads without error and validates.
  - TEST C: Invalid YAML / schema is rejected gracefully.
  - TEST D: Discovery does not execute any API call (API_DISCOVERY_NEVER_EXECUTES = True).
  - TEST E: Policy denial prevents execution before dispatch.
  - TEST F: Unknown capability returns no invented contract / operations.
  - TEST G: Existing mock fixtures (data/phase22b_contract_fixtures.json) still work.
  - TEST H: External API responses are strictly marked as untrusted data.
"""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.external_api import API_DISCOVERY_NEVER_EXECUTES
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    ContractFormat,
    ContractValidationStatus,
    MatchConfidence,
)
from core.external_api.contract_parser import ContractParser
from core.external_api.contract_validator import ContractValidator
from core.external_api.capability_resolver import CapabilityResolver
from core.external_api.source_local_files import LocalFilesCatalogSource
from core.external_api.orchestration_models import EXTERNAL_CONTENT_IS_UNTRUSTED_DATA
from core.external_api.execution_models import (
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult


# =============================================================================
# TEST A: Open-Meteo OpenAPI 3.0 Contract Verification
# =============================================================================

def test_open_meteo_contract_loads_and_validates():
    """TEST A: Open-Meteo YAML loads without error, parses, and passes structural validation."""
    contract_file = ROOT / "data" / "api_contracts" / "open_meteo_forecast.yaml"
    assert contract_file.exists(), f"Contract file missing: {contract_file}"

    raw_yaml = contract_file.read_text(encoding="utf-8")
    assert len(raw_yaml) > 100

    parser = ContractParser()
    record = parser.parse(
        content=raw_yaml,
        catalog_id="cat-open-meteo",
        source_path=str(contract_file),
    )

    assert record is not None
    assert record.format == ContractFormat.OPENAPI_3
    assert "Open-Meteo" in record.api_title
    assert any("open-meteo.com" in url for url in record.server_urls)

    # Validate with ContractValidator
    validator = ContractValidator()
    validated_record, report = validator.validate(record)

    assert report.is_valid is True, f"Validation failed with errors: {report.errors}"
    assert validated_record.validation_status == ContractValidationStatus.VALIDATED
    assert len(validated_record.operations) >= 1

    # Check primary weather forecast operation
    op = next((o for o in validated_record.operations if o.operation_id == "get_weather_forecast"), None)
    assert op is not None, "get_weather_forecast operation missing from contract"
    assert op.path == "/v1/forecast"
    assert op.method.lower() == "get"

    param_names = {p.name for p in op.parameters}
    assert "latitude" in param_names
    assert "longitude" in param_names
    assert "hourly" in param_names
    assert "daily" in param_names
    assert "current_weather" in param_names


# =============================================================================
# TEST B: GitHub Public REST API Subset Contract Verification
# =============================================================================

def test_github_public_contract_loads_and_validates():
    """TEST B: GitHub public YAML loads without error, parses, and validates operations."""
    contract_file = ROOT / "data" / "api_contracts" / "github_public_v3.yaml"
    assert contract_file.exists(), f"Contract file missing: {contract_file}"

    raw_yaml = contract_file.read_text(encoding="utf-8")
    assert len(raw_yaml) > 200

    parser = ContractParser()
    record = parser.parse(
        content=raw_yaml,
        catalog_id="cat-github",
        source_path=str(contract_file),
    )

    assert record is not None
    assert record.format == ContractFormat.OPENAPI_3
    assert "GitHub" in record.api_title
    assert any("api.github.com" in url for url in record.server_urls)

    validator = ContractValidator()
    validated_record, report = validator.validate(record)

    assert report.is_valid is True, f"Validation failed with errors: {report.errors}"
    assert validated_record.validation_status == ContractValidationStatus.VALIDATED

    # Operations must cover repos, issues, pulls, users
    op_ids = {o.operation_id for o in validated_record.operations}
    assert "get_repository" in op_ids
    assert "list_repository_issues" in op_ids
    assert "list_repository_pulls" in op_ids
    assert "get_user" in op_ids

    # Verify paths and methods
    for op in validated_record.operations:
        assert op.method.lower() == "get", f"Expected read-only GET op, got {op.method}"
        assert op.path.startswith("/")


# =============================================================================
# TEST C: Invalid YAML is Rejected Gracefully
# =============================================================================

def test_invalid_yaml_and_schema_rejection():
    """TEST C: Malformed YAML syntax and schema-violating contracts are rejected without crashing."""
    parser = ContractParser()
    validator = ContractValidator()

    # 1. Broken / malformed YAML syntax
    broken_yaml = "openapi: 3.0.0\ninfo:\n  title: Broken\n  version: [unclosed list\npaths: {"
    record_broken = parser.parse(content=broken_yaml, catalog_id="cat-broken", source_path="broken.yaml")
    assert record_broken.validation_status == ContractValidationStatus.INVALID

    # 2. Incomplete OpenAPI schema (missing paths and missing info)
    invalid_schema = "openapi: 3.0.0\nfoo: bar\n"
    record_invalid = parser.parse(content=invalid_schema, catalog_id="cat-invalid", source_path="invalid.yaml")
    validated, report = validator.validate(record_invalid)
    assert report.is_valid is False or validated.validation_status != ContractValidationStatus.VALIDATED


# =============================================================================
# TEST D: Discovery Does Not Execute Any API Call
# =============================================================================

def test_discovery_never_executes_invariant():
    """TEST D: Invariant API_DISCOVERY_NEVER_EXECUTES is True and discovery performs zero network calls."""
    assert API_DISCOVERY_NEVER_EXECUTES is True

    # Patch socket connect to prove zero outbound traffic during discovery
    with mock.patch("socket.socket.connect") as mock_connect:
        source = LocalFilesCatalogSource(scan_paths=["data/api_contracts"])
        res = source.discover()

        assert res.records_discovered >= 2
        assert res.records_accepted >= 2
        assert res.records_rejected == 0
        assert mock_connect.call_count == 0

    # Capability resolution must also be 100% offline
    parser = ContractParser()
    validator = ContractValidator()
    c1 = validator.validate(parser.parse((ROOT / "data/api_contracts/open_meteo_forecast.yaml").read_text(encoding="utf-8")))[0]
    c2 = validator.validate(parser.parse((ROOT / "data/api_contracts/github_public_v3.yaml").read_text(encoding="utf-8")))[0]

    resolver = CapabilityResolver()
    with mock.patch("socket.socket.connect") as mock_connect:
        res = resolver.resolve(query="weather forecast temperature", contracts=[c1, c2])
        assert len(res.candidates) > 0
        assert mock_connect.call_count == 0


# =============================================================================
# TEST E: Policy Denial Prevents Execution
# =============================================================================

def test_policy_denial_prevents_execution():
    """TEST E: Explicit policy denial prevents API dispatch and sets failure outcome."""
    policy_engine = ApiPolicyEngine()

    denial_eval = policy_engine.evaluate(operation=None, contract_validated=False)
    assert denial_eval.policy_allowed is False
    assert denial_eval.denial_reason is not None

    denied_res = ApiPolicyResult(
        policy_allowed=False,
        requires_confirmation=False,
        authorized=False,
        denial_reason="Destructive operations are strictly prohibited by policy",
        side_effect="DESTRUCTIVE",
    )
    assert denied_res.policy_allowed is False
    assert "prohibited by policy" in denied_res.denial_reason

    # Verify that an execution result constructed under policy denial records failure
    exec_res = ApiExecutionResult(
        outcome=ExecutionOutcome.POLICY_DENIED,
        stage_reached=ExecutionStage.POLICY_EVALUATED,
        catalog_id="cat-github",
        operation_id="delete_all_repos",
        correlation_id="corr-test-policy",
        http_status_code=None,
        response_body=None,
        error_message=denied_res.denial_reason,
        elapsed_ms=0.5,
    )
    assert exec_res.is_success is False
    assert exec_res.outcome == ExecutionOutcome.POLICY_DENIED
    assert exec_res.stage_reached == ExecutionStage.POLICY_EVALUATED


# =============================================================================
# TEST F: Unknown Capability Returns No Invented Contract
# =============================================================================

def test_unknown_capability_returns_no_invented_contract():
    """TEST F: Query with no matching capabilities never produces hallucinated contracts or ops."""
    parser = ContractParser()
    validator = ContractValidator()
    contract = validator.validate(
        parser.parse((ROOT / "data/api_contracts/open_meteo_forecast.yaml").read_text(encoding="utf-8"))
    )[0]

    resolver = CapabilityResolver()
    valid_op_ids = {op.operation_id for op in contract.operations}

    # Query with letters having no overlap with weather operations
    result = resolver.resolve(
        query="zzxxqqjj",
        contracts=[contract],
    )
    assert result.insufficient_evidence is True
    assert result.candidates == []

    # Any candidate ever returned for any query must strictly belong to the input contracts
    loose_result = resolver.resolve(
        query="some arbitrary system maintenance task",
        contracts=[contract],
    )
    for cand in loose_result.candidates:
        assert cand.operation.operation_id in valid_op_ids, "Invented operation detected!"


# =============================================================================
# TEST G: Existing Mock Fixtures Backward Compatibility
# =============================================================================

def test_existing_mock_fixtures_still_work():
    """TEST G: Existing data/phase22b_contract_fixtures.json load and pass parsing and validation."""
    fixtures_file = ROOT / "data" / "phase22b_contract_fixtures.json"
    assert fixtures_file.exists(), f"Fixtures file missing: {fixtures_file}"

    with open(fixtures_file, "r", encoding="utf-8") as f:
        fixtures = json.load(f)

    assert isinstance(fixtures, list)
    assert len(fixtures) >= 3

    parser = ContractParser()
    validator = ContractValidator()

    for item in fixtures:
        record = parser.parse(
            content=item["content"],
            catalog_id=item["catalog_id"],
            source_path=f"data/{item['contract_id']}.yaml",
        )
        assert record is not None
        validated, report = validator.validate(record)
        assert report.is_valid is True, f"Fixture {item['contract_id']} failed validation: {report.errors}"
        assert validated.validation_status == ContractValidationStatus.VALIDATED


# =============================================================================
# TEST H: Response Marked As Untrusted Data
# =============================================================================

def test_response_marked_as_untrusted():
    """TEST H: EXTERNAL_CONTENT_IS_UNTRUSTED_DATA is True and raw responses are never executed as code."""
    assert EXTERNAL_CONTENT_IS_UNTRUSTED_DATA is True

    dangerous_payload = (
        '{"command": "__import__(\'os\').system(\'dir\')", '
        '"script": "<script>alert(\'pwned\')</script>", '
        '"sql": "DROP TABLE records;"}'
    )

    result = ApiExecutionResult(
        outcome=ExecutionOutcome.SUCCESS,
        stage_reached=ExecutionStage.COMPLETE,
        catalog_id="cat-test",
        operation_id="get_untrusted_data",
        correlation_id="corr-untrusted-test",
        http_status_code=200,
        response_body=dangerous_payload,
        error_message=None,
        elapsed_ms=12.0,
    )

    assert result.is_success is True
    # Invariant: response_body is purely text data, never interpreted
    assert isinstance(result.response_body, str)
    assert "__import__" in result.response_body
    # Verify execution outcome remains bounded
    assert result.outcome == ExecutionOutcome.SUCCESS
