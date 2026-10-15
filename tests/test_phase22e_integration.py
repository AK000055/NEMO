"""
tests/test_phase22e_integration.py
====================================
NEMO Phase 22E Test Suite: KnowledgeEngine & Universal Desktop Integration

Test Groups:
  A: ExternalApiAdapter -- basic structure, BaseAdapter contract, RAW state, safety
  B: ExternalApiAdapter discovery -- valid goal, insufficient evidence, ambiguity, citations
  C: ExternalApiAdapter invariants -- empty contracts, error handling, no HTTP, constants
  D: ApiDiscoveryResult -- serialization safety, top candidate, ambiguity, evidence propagation
  E: ApiCapabilityService.discover() -- contract querying, no execution, filtering
  F: ApiCapabilityService.execute_capability() -- delegation to ApiExecutionEngine, error handling, safety
  G: ApiCapabilityService.prepare_confirmation() -- ConfirmationRequest creation, fingerprinting, denial blocking
  H: ApiCapabilityService.get_execution_requirements() -- confirmation & credential requirements, safety
  I: ApiCapabilitySelector.evaluate_for_goal() -- internal capability preference, ambiguity, empty contracts
  J: ApiCapabilitySelector.is_api_goal() -- matching contract detection, thresholding
  K: No direct HTTP paths -- verify no HTTP outside ApiExecutionEngine
  L: Policy integration -- policy denial exclusion, confirmation propagation, side-effect metadata
  M: Credential safety -- zero credential leakage across all models and serializers
  N: Failure handling -- empty states, unvalidated contracts, transport failure, ambiguity messages
  O: Regression compatibility & invariants
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from core.external_api.api_capability_service import (
    ApiCapabilityResult,
    ApiCapabilityService,
    ApiDiscoveryResult,
)
from core.external_api.capability_resolver import CapabilityResolver
from core.external_api.confirmation_binding import (
    ConfirmationRequest,
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
    ContractFormat,
    ContractValidationStatus,
    MatchConfidence,
    OperationParameter,
    ParameterLocation,
    RequestBodyMeta,
    ResponseMeta,
    SecurityRequirement,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.credential_manager import (
    CredentialManager,
    CredentialReference,
    CredentialResolutionResult,
)
from core.external_api.desktop_api_planner import (
    ApiCapabilitySelector,
    CapabilityOption,
    CapabilitySelectionResult,
)
from core.external_api.execution_engine import ApiExecutionEngine
from core.external_api.execution_models import (
    API_DISCOVERY_NEVER_EXECUTES,
    ApiExecutionRequest,
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.knowledge_adapter import (
    API_DISCOVERY_NEVER_EXECUTES as ADAPTER_NO_EXEC,
    ExternalApiAdapter,
)
from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
)
from core.external_api.network_policy import NetworkSecurityPolicy, NetworkValidationResult
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.risk_classifier import (
    ClassificationResult,
    OperationSideEffectClassifier,
    SideEffectClass,
)
from core.external_api.security_auditor import SecurityAuditor, SecurityEventType
from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.package import EvidenceItem, KnowledgeState
from core.knowledge.request import KnowledgeRequest


# =============================================================================
# Test Helpers & Fixtures
# =============================================================================

def make_catalog_record(
    catalog_id: str = "cat-weather",
    name: str = "Weather Service",
    base_url: str = "https://api.weather-safe-test.org/v1",
    documentation_url: Optional[str] = None,
) -> ApiCatalogRecord:
    doc_url = documentation_url or f"https://{catalog_id}.example.test/docs"
    return ApiCatalogRecord(
        catalog_id=catalog_id,
        name=name,
        normalized_name=name.lower().replace(" ", "_"),
        source_type=CatalogSourceType.PUBLIC_APIS,
        description="Public safe weather query API",
        category="Weather",
        normalized_category="weather",
        documentation_url=doc_url,
        base_url=base_url,
        auth_scheme=ApiAuthScheme.API_KEY,
        https=HttpsPolicy.YES,
        cors=CorsPolicy.YES,
        lifecycle_state=CatalogLifecycleState.PARSED,
    )


def make_operation(
    operation_id: str = "get_current_weather",
    catalog_id: str = "cat-weather",
    contract_id: str = "contract-weather",
    method: str = "get",
    path: str = "/weather/{city}",
    summary: str = "Get current weather by city",
    description: str = "Retrieves current temperature and humidity for a specified city",
    security: Optional[List[SecurityRequirement]] = None,
    parameters: Optional[List[OperationParameter]] = None,
) -> ApiOperation:
    if parameters is None:
        if "{city}" in path:
            params = [
                OperationParameter(
                    name="city",
                    location=ParameterLocation.PATH,
                    required=True,
                    schema_type="string",
                    description="Target city name",
                )
            ]
        else:
            params = []
    else:
        params = parameters

    return ApiOperation(
        operation_id=operation_id,
        catalog_id=catalog_id,
        contract_id=contract_id,
        method=method,
        path=path,
        summary=summary,
        description=description,
        parameters=params,
        security=security or [],
    )


def make_contract_record(
    contract_id: str = "contract-weather",
    catalog_id: str = "cat-weather",
    operations: Optional[List[ApiOperation]] = None,
    validation_status: ContractValidationStatus = ContractValidationStatus.VALIDATED,
    api_title: str = "Weather Service API",
) -> ApiContractRecord:
    ops = operations if operations is not None else [make_operation(catalog_id=catalog_id, contract_id=contract_id)]
    return ApiContractRecord(
        contract_id=contract_id,
        catalog_id=catalog_id,
        source_path="/schemas/weather.yaml",
        format=ContractFormat.OPENAPI_3,
        format_version="3.0.0",
        api_title=api_title,
        api_description="A safe weather query API",
        api_version="1.0.0",
        server_urls=["https://api.weather-safe-test.org/v1"],
        operations=ops,
        validation_status=validation_status,
        content_hash="weather_contract_hash_123",
    )


class MockSecureTransport:
    """Mock transport that simulates HTTP responses safely without network access."""

    def __init__(self, should_succeed: bool = True, status_code: int = 200, body: str = '{"status":"ok"}'):
        self.should_succeed = should_succeed
        self.status_code = status_code
        self.body = body
        self.calls: List[Dict[str, Any]] = []

    def execute(self, **kwargs) -> Any:
        self.calls.append(kwargs)
        from core.external_api.secure_transport import TransportResult
        if self.should_succeed:
            return TransportResult(
                success=True,
                http_status_code=self.status_code,
                response_headers={"content-type": "application/json"},
                response_body=self.body,
                response_size_bytes=len(self.body),
                error_message=None,
                redirect_count=0,
                elapsed_ms=12.5,
                timed_out=False,
                size_exceeded=False,
            )
        return TransportResult(
            success=False,
            http_status_code=None,
            response_headers={},
            response_body=None,
            response_size_bytes=0,
            error_message="Simulated network failure",
            redirect_count=0,
            elapsed_ms=5.0,
            timed_out=False,
            size_exceeded=False,
        )


@pytest.fixture
def test_environment():
    """Builds a complete, integrated test environment for Phase 22E."""
    cat_reg = ApiCatalogRegistry()
    cat_rec = make_catalog_record()
    cat_reg.register(cat_rec)

    contract_reg = ContractRegistry()
    weather_op = make_operation()
    weather_contract = make_contract_record(operations=[weather_op])
    contract_reg.register(weather_contract)

    cred_mgr = CredentialManager()
    cred_mgr.register_reference(
        CredentialReference(
            ref_name="WEATHER_KEY",
            scheme="api_key",
            env_var_name="WEATHER_API_KEY_ENV",
        )
    )

    conf_store = ConfirmationStore()
    net_policy = NetworkSecurityPolicy()
    # Mock validate_url to prevent real DNS resolution in tests
    net_policy.validate_url = MagicMock(
        return_value=NetworkValidationResult(
            allowed=True,
            url="https://api.weather-safe-test.org/v1",
            resolved_ip="93.184.216.34",
        )
    )

    risk_classifier = OperationSideEffectClassifier()
    policy_engine = ApiPolicyEngine(classifier=risk_classifier, contract_registry=contract_reg)
    security_auditor = SecurityAuditor()
    mock_transport = MockSecureTransport()

    execution_engine = ApiExecutionEngine(
        catalog_registry=cat_reg,
        contract_registry=contract_reg,
        credential_manager=cred_mgr,
        network_policy=net_policy,
        policy_engine=policy_engine,
        confirmation_store=conf_store,
        security_auditor=security_auditor,
        transport=mock_transport,
    )

    capability_resolver = CapabilityResolver()

    api_service = ApiCapabilityService(
        execution_engine=execution_engine,
        catalog_registry=cat_reg,
        contract_registry=contract_reg,
        policy_engine=policy_engine,
        confirmation_store=conf_store,
        credential_manager=cred_mgr,
        capability_resolver=capability_resolver,
    )

    adapter = ExternalApiAdapter(
        catalog_registry=cat_reg,
        contract_registry=contract_reg,
        capability_resolver=capability_resolver,
        policy_engine=policy_engine,
    )

    selector = ApiCapabilitySelector(
        api_service=api_service,
        min_confidence_threshold=0.40,
    )

    return {
        "catalog_registry": cat_reg,
        "contract_registry": contract_reg,
        "credential_manager": cred_mgr,
        "confirmation_store": conf_store,
        "policy_engine": policy_engine,
        "security_auditor": security_auditor,
        "execution_engine": execution_engine,
        "capability_resolver": capability_resolver,
        "api_service": api_service,
        "adapter": adapter,
        "selector": selector,
        "weather_op": weather_op,
        "weather_contract": weather_contract,
        "mock_transport": mock_transport,
        "network_policy": net_policy,
    }


# =============================================================================
# GROUP A: ExternalApiAdapter -- Basic Structure & BaseAdapter Contract
# =============================================================================

class TestGroupAExternalApiAdapterBasic:
    def test_adapter_class_attributes(self):
        assert ExternalApiAdapter.source_name == "api"
        assert ExternalApiAdapter.source_name == KnowledgeSource.API.value
        assert ExternalApiAdapter.priority == 40
        assert ExternalApiAdapter.supports_parallel is True
        assert ExternalApiAdapter.supports_recency is False
        assert ExternalApiAdapter.supports_citations is True
        assert ExternalApiAdapter.version == "22E.1"
        assert ExternalApiAdapter.API_DISCOVERY_NEVER_EXECUTES is True
        assert ADAPTER_NO_EXEC is True

    def test_adapter_inheritance(self, test_environment):
        adapter = test_environment["adapter"]
        assert isinstance(adapter, BaseAdapter)

    def test_adapter_health_check(self, test_environment):
        adapter = test_environment["adapter"]
        assert adapter.health_check() is True

        disabled_adapter = ExternalApiAdapter(
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            config={"enabled": False},
        )
        assert disabled_adapter.health_check() is False

    def test_adapter_metadata(self, test_environment):
        adapter = test_environment["adapter"]
        meta = adapter.metadata()
        assert meta["source_name"] == "api"
        assert meta["priority"] == 40
        assert meta["enabled"] is True
        assert meta["version"] == "22E.1"
        assert "password" not in meta
        assert "key" not in meta

    def test_adapter_acquire_never_raises_on_invalid_inputs(self, test_environment):
        adapter = test_environment["adapter"]
        assert adapter.acquire(None) == []  # type: ignore
        assert adapter.acquire("") == []
        assert adapter.acquire("   ") == []
        assert adapter.acquire(12345) == []  # type: ignore

    def test_adapter_empty_registry_returns_empty(self):
        empty_cat = ApiCatalogRegistry()
        empty_contract = ContractRegistry()
        adapter = ExternalApiAdapter(catalog_registry=empty_cat, contract_registry=empty_contract)
        assert adapter.acquire("get current weather") == []

    def test_adapter_returns_evidence_items_with_raw_state(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        assert len(items) > 0
        for item in items:
            assert isinstance(item, EvidenceItem)
            assert item.source == KnowledgeSource.API
            assert item.state == KnowledgeState.RAW
            assert item.metadata["discovery_only"] is True

    def test_adapter_evidence_items_contain_no_credentials(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        assert len(items) > 0
        for item in items:
            for forbidden in ["password", "token", "secret", "private_key"]:
                assert forbidden not in item.content.lower()
                assert forbidden not in str(item.metadata).lower()


# =============================================================================
# GROUP B: ExternalApiAdapter Discovery Details
# =============================================================================

class TestGroupBExternalApiAdapterDiscovery:
    def test_adapter_valid_goal_returns_evidence(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        assert len(items) >= 1
        top_item = items[0]
        assert "weather" in top_item.title.lower()
        assert top_item.citation == "catalog:cat-weather/op:get_current_weather"
        assert top_item.confidence > 0.0

    def test_adapter_insufficient_evidence_returns_empty(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("zzzzzzzzzzzzz")
        assert items == []

    def test_adapter_ambiguity_flagged_in_metadata(self, test_environment):
        contract_reg = test_environment["contract_registry"]
        # Add a second almost identical operation to induce ambiguity
        op2 = make_operation(
            operation_id="get_weather_current",
            summary="Get current weather by city",
            description="Retrieves current temperature and humidity for a specified city",
        )
        contract2 = make_contract_record(
            contract_id="contract-weather-2",
            catalog_id="cat-weather",
            operations=[op2],
        )
        contract_reg.register(contract2)

        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather by city")
        assert len(items) >= 2
        # Verify ambiguity flag is recorded in metadata
        assert items[0].metadata["ambiguous"] is True

    def test_adapter_citation_format(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        assert len(items) > 0
        assert items[0].citation.startswith("catalog:cat-weather/op:")

    def test_adapter_confidence_from_candidate_score(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather by city")
        assert len(items) > 0
        assert 0.0 <= items[0].confidence <= 1.0


# =============================================================================
# GROUP C: ExternalApiAdapter Invariants & Network Safety
# =============================================================================

class TestGroupCExternalApiAdapterInvariants:
    def test_acquire_with_no_contracts_returns_empty(self, test_environment):
        empty_contract_reg = ContractRegistry()
        adapter = ExternalApiAdapter(
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=empty_contract_reg,
        )
        assert adapter.acquire("get current weather") == []

    def test_acquire_never_raises_on_internal_exception(self, test_environment):
        mock_resolver = MagicMock(spec=CapabilityResolver)
        mock_resolver.resolve.side_effect = RuntimeError("Simulated resolver explosion")

        adapter = ExternalApiAdapter(
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            capability_resolver=mock_resolver,
        )
        result = adapter.acquire("get current weather")
        assert result == []

    def test_adapter_invariant_constant(self):
        assert ExternalApiAdapter.API_DISCOVERY_NEVER_EXECUTES is True

    def test_no_http_calls_during_acquire(self, test_environment):
        adapter = test_environment["adapter"]
        with patch("urllib3.PoolManager.request") as mock_urllib3:
            with patch("socket.socket.connect") as mock_socket:
                items = adapter.acquire("get current weather")
                assert mock_urllib3.call_count == 0
                assert mock_socket.call_count == 0


# =============================================================================
# GROUP D: ApiDiscoveryResult Models
# =============================================================================

class TestGroupDApiDiscoveryResult:
    def test_discovery_result_to_dict_safe(self, test_environment):
        weather_op = test_environment["weather_op"]
        weather_contract = test_environment["weather_contract"]
        candidate = CapabilityCandidate(
            operation=weather_op,
            contract=weather_contract,
            score=0.88,
            confidence=MatchConfidence.HIGH,
            match_evidence=["summary match"],
        )
        policy_res = ApiPolicyResult(
            policy_allowed=True,
            requires_confirmation=False,
            side_effect="READ_ONLY",
        )
        disc = ApiDiscoveryResult(
            goal="get weather",
            candidates=[candidate],
            is_ambiguous=False,
            insufficient_evidence=False,
            top_candidate=candidate,
            policy_results={"get_current_weather": policy_res},
        )
        d = disc.to_dict()
        assert d["goal"] == "get weather"
        assert d["candidate_count"] == 1
        assert d["top_candidate"]["operation_id"] == "get_current_weather"
        assert d["is_ambiguous"] is False
        assert "password" not in str(d).lower()
        assert "secret" not in str(d).lower()

    def test_discovery_result_top_candidate_populated(self, test_environment):
        api_service = test_environment["api_service"]
        res = api_service.discover("get current weather")
        assert res.top_candidate is not None
        assert res.top_candidate.operation.operation_id == "get_current_weather"

    def test_discovery_result_top_candidate_none_when_empty(self, test_environment):
        api_service = test_environment["api_service"]
        res = api_service.discover("zzzzzzzzzzzzz")
        assert res.top_candidate is None
        assert res.insufficient_evidence is True

    def test_discovery_result_ambiguity_propagated(self, test_environment):
        disc = ApiDiscoveryResult(
            goal="test",
            candidates=[],
            is_ambiguous=True,
            insufficient_evidence=False,
            top_candidate=None,
        )
        assert disc.is_ambiguous is True
        assert disc.to_dict()["is_ambiguous"] is True


# =============================================================================
# GROUP E: ApiCapabilityService.discover()
# =============================================================================

class TestGroupEApiCapabilityServiceDiscover:
    def test_service_discover_valid_goal(self, test_environment):
        api_service = test_environment["api_service"]
        res = api_service.discover("get current weather")
        assert res.insufficient_evidence is False
        assert len(res.candidates) > 0
        assert "get_current_weather" in res.policy_results

    def test_service_discover_never_triggers_execution(self, test_environment):
        api_service = test_environment["api_service"]
        mock_transport = test_environment["mock_transport"]
        res = api_service.discover("get current weather")
        assert len(mock_transport.calls) == 0

    def test_service_discover_catalog_ids_filter(self, test_environment):
        api_service = test_environment["api_service"]
        res_matching = api_service.discover("weather", catalog_ids=["cat-weather"])
        assert len(res_matching.candidates) > 0

        res_non_matching = api_service.discover("weather", catalog_ids=["non-existent-catalog"])
        assert len(res_non_matching.candidates) == 0
        assert res_non_matching.insufficient_evidence is True

    def test_service_discover_unvalidated_contracts_excluded(self, test_environment):
        contract_reg = test_environment["contract_registry"]
        # Add an unvalidated contract
        unvalidated_op = make_operation(operation_id="unvalidated_op", catalog_id="cat-unvalidated")
        unvalidated_contract = make_contract_record(
            contract_id="contract-unvalidated",
            catalog_id="cat-unvalidated",
            operations=[unvalidated_op],
            validation_status=ContractValidationStatus.INVALID,
        )
        contract_reg.register(unvalidated_contract)

        api_service = test_environment["api_service"]
        res = api_service.discover("unvalidated", catalog_ids=["cat-unvalidated"])
        assert len(res.candidates) == 0


# =============================================================================
# GROUP F: ApiCapabilityService.execute_capability()
# =============================================================================

class TestGroupFApiCapabilityServiceExecuteCapability:
    def test_execute_capability_delegates_to_engine(self, test_environment):
        api_service = test_environment["api_service"]
        weather_op = test_environment["weather_op"]
        weather_contract = test_environment["weather_contract"]
        candidate = CapabilityCandidate(
            operation=weather_op,
            contract=weather_contract,
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        result = api_service.execute_capability(
            candidate=candidate,
            base_url="https://api.weather-safe-test.org/v1",
            path_params={"city": "London"},
        )
        assert result.executed is True
        assert result.execution_result is not None
        assert result.execution_result.is_success is True
        assert result.execution_result.http_status_code == 200

    def test_execute_capability_policy_denial_blocks_execution(self, test_environment):
        mock_policy_engine = MagicMock(spec=ApiPolicyEngine)
        mock_policy_engine.evaluate.return_value = ApiPolicyResult(
            policy_allowed=False,
            requires_confirmation=False,
            denial_reason="Operation violates enterprise safety policy",
        )

        service = ApiCapabilityService(
            execution_engine=test_environment["execution_engine"],
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            policy_engine=mock_policy_engine,
            confirmation_store=test_environment["confirmation_store"],
            credential_manager=test_environment["credential_manager"],
        )

        candidate = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        res = service.execute_capability(
            candidate=candidate,
            base_url="https://api.weather-safe-test.org/v1",
        )
        assert res.executed is False
        assert "Policy denied" in res.outcome_summary
        assert res.execution_result is None

    def test_execute_capability_confirmation_required_surfaced(self, test_environment):
        # Create an operation that requires confirmation (WRITE)
        cat_id = "cat-weather-write"
        test_environment["catalog_registry"].register(
            make_catalog_record(
                catalog_id=cat_id,
                name="Weather Alert Service",
                base_url="https://api.weather-safe-test.org/v3",
            )
        )

        write_op = make_operation(
            operation_id="update_weather_alert",
            catalog_id=cat_id,
            method="post",
            path="/weather/alerts",
            summary="Update weather alert notice",
            description="Publish or modify active weather warning notifications",
        )
        contract = make_contract_record(
            contract_id="contract-weather-write",
            catalog_id=cat_id,
            operations=[write_op],
        )
        test_environment["contract_registry"].register(contract)

        candidate = CapabilityCandidate(
            operation=write_op,
            contract=contract,
            score=0.95,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        api_service = test_environment["api_service"]
        # Call execute without binding_id
        res = api_service.execute_capability(
            candidate=candidate,
            base_url="https://api.weather-safe-test.org/v3",
        )
        assert res.executed is False
        assert res.requires_confirmation is True
        assert res.confirmation_binding_id is not None
        assert "Confirmation required" in res.outcome_summary

    def test_execute_capability_with_confirmed_binding_succeeds(self, test_environment):
        cat_id = "cat-weather-create"
        test_environment["catalog_registry"].register(
            make_catalog_record(
                catalog_id=cat_id,
                name="Weather Creation Service",
                base_url="https://api.weather-safe-test.org/v2",
            )
        )

        write_op = make_operation(
            operation_id="create_weather_station",
            catalog_id=cat_id,
            method="post",
            path="/weather/stations",
            summary="Create a new weather monitoring station",
            description="Registers a new sensor observation station",
        )
        contract = make_contract_record(
            contract_id="contract-weather-create",
            catalog_id=cat_id,
            operations=[write_op],
        )
        test_environment["contract_registry"].register(contract)

        candidate = CapabilityCandidate(
            operation=write_op,
            contract=contract,
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        api_service = test_environment["api_service"]
        # 1. Prepare confirmation binding
        conf_req = api_service.prepare_confirmation(candidate=candidate)
        assert conf_req.binding_id is not None

        # 2. Execute with binding_id (ApiExecutionEngine verifies and confirms in Stage 9)
        res = api_service.execute_capability(
            candidate=candidate,
            base_url="https://api.weather-safe-test.org/v2",
            binding_id=conf_req.binding_id,
        )
        assert res.executed is True
        assert res.execution_result is not None
        assert res.execution_result.is_success is True


# =============================================================================
# GROUP G: ApiCapabilityService.prepare_confirmation()
# =============================================================================

class TestGroupGApiCapabilityServicePrepareConfirmation:
    def test_prepare_confirmation_creates_valid_binding(self, test_environment):
        api_service = test_environment["api_service"]
        candidate = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        conf_req = api_service.prepare_confirmation(
            candidate=candidate,
            query_params={"units": "metric"},
        )
        assert isinstance(conf_req, ConfirmationRequest)
        assert conf_req.binding_id is not None
        assert conf_req.operation_id == "get_current_weather"
        assert conf_req.catalog_id == "cat-weather"

    def test_prepare_confirmation_fingerprint_matches(self, test_environment):
        api_service = test_environment["api_service"]
        candidate = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        expected_fp = compute_request_fingerprint(
            method="get",
            path="/weather/{city}",
            params={"city": "Berlin"},
            body=None,
        )
        conf_req = api_service.prepare_confirmation(
            candidate=candidate,
            query_params={"city": "Berlin"},
        )
        assert conf_req.request_fingerprint == expected_fp

    def test_prepare_confirmation_policy_denied_raises_error(self, test_environment):
        mock_policy = MagicMock(spec=ApiPolicyEngine)
        mock_policy.evaluate.return_value = ApiPolicyResult(
            policy_allowed=False,
            requires_confirmation=False,
            denial_reason="Prohibited operation",
        )

        service = ApiCapabilityService(
            execution_engine=test_environment["execution_engine"],
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            policy_engine=mock_policy,
            confirmation_store=test_environment["confirmation_store"],
            credential_manager=test_environment["credential_manager"],
        )

        candidate = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.8,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        with pytest.raises(ValueError, match="Policy denied operations cannot be confirmed"):
            service.prepare_confirmation(candidate=candidate)


# =============================================================================
# GROUP H: ApiCapabilityService.get_execution_requirements()
# =============================================================================

class TestGroupHApiCapabilityServiceGetExecutionRequirements:
    def test_requirements_no_auth_read_only(self, test_environment):
        api_service = test_environment["api_service"]
        candidate = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.85,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        reqs = api_service.get_execution_requirements(candidate)
        assert reqs["requires_credentials"] is False
        assert reqs["required_credential_refs"] == []
        assert reqs["requires_confirmation"] is False
        assert reqs["policy_side_effect"].lower() == "read_only"
        assert reqs["policy_allowed"] is True

    def test_requirements_with_security_requirement(self, test_environment):
        sec_op = make_operation(
            operation_id="authenticated_weather",
            security=[SecurityRequirement(scheme_name="api_key_auth", scopes=[])],
        )
        contract = make_contract_record(
            contract_id="contract-auth",
            catalog_id="cat-weather",
            operations=[sec_op],
        )
        test_environment["contract_registry"].register(contract)

        candidate = CapabilityCandidate(
            operation=sec_op,
            contract=contract,
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        api_service = test_environment["api_service"]
        reqs = api_service.get_execution_requirements(candidate)
        assert reqs["requires_credentials"] is True
        assert "api_key_auth" in reqs["required_credential_refs"]
        assert "password" not in str(reqs).lower()
        assert "secret" not in str(reqs).lower()


# =============================================================================
# GROUP I: ApiCapabilitySelector.evaluate_for_goal()
# =============================================================================

class TestGroupIApiCapabilitySelectorEvaluateForGoal:
    def test_evaluate_for_goal_returns_selection_result(self, test_environment):
        selector = test_environment["selector"]
        res = selector.evaluate_for_goal("get current weather")
        assert isinstance(res, CapabilitySelectionResult)
        assert res.selected is not None
        assert res.selected.capability_type == "external_api"
        assert res.is_ambiguous is False

    def test_evaluate_for_goal_internal_preferred(self, test_environment):
        selector = test_environment["selector"]
        res = selector.evaluate_for_goal(
            goal="get current weather",
            has_internal_capability=True,
        )
        assert res.selected is not None
        assert res.selected.capability_type == "internal"
        assert res.selected.confidence == 0.95
        assert "internal desktop" in res.recommended_next_step.lower()
        # API options are still available in all_options as alternatives
        assert any(opt.capability_type == "external_api" for opt in res.all_options)

    def test_evaluate_for_goal_empty_contracts_selected_none(self):
        empty_cat = ApiCatalogRegistry()
        empty_cont = ContractRegistry()
        empty_cred = CredentialManager()
        empty_conf = ConfirmationStore()
        pol_eng = ApiPolicyEngine(contract_registry=empty_cont)
        exec_eng = MagicMock(spec=ApiExecutionEngine)

        service = ApiCapabilityService(
            execution_engine=exec_eng,
            catalog_registry=empty_cat,
            contract_registry=empty_cont,
            policy_engine=pol_eng,
            confirmation_store=empty_conf,
            credential_manager=empty_cred,
        )
        selector = ApiCapabilitySelector(api_service=service)

        res = selector.evaluate_for_goal("get current weather")
        assert res.selected is None
        assert res.all_options == []
        assert res.is_ambiguous is False

    def test_evaluate_for_goal_ambiguity_reported(self, test_environment):
        contract_reg = test_environment["contract_registry"]
        op2 = make_operation(
            operation_id="get_weather_current",
            summary="Get current weather by city",
            description="Retrieves current temperature and humidity for a specified city",
        )
        contract2 = make_contract_record(
            contract_id="contract-weather-2",
            catalog_id="cat-weather",
            operations=[op2],
        )
        contract_reg.register(contract2)

        selector = test_environment["selector"]
        res = selector.evaluate_for_goal("get current weather by city")
        assert res.is_ambiguous is True
        assert "Multiple API candidates match" in res.ambiguity_explanation
        assert "Clarify" in res.recommended_next_step


# =============================================================================
# GROUP J: ApiCapabilitySelector.is_api_goal()
# =============================================================================

class TestGroupJApiCapabilitySelectorIsApiGoal:
    def test_is_api_goal_true_for_matching_contract(self, test_environment):
        selector = test_environment["selector"]
        assert selector.is_api_goal("get current weather") is True

    def test_is_api_goal_false_for_no_matching_contracts(self, test_environment):
        selector = test_environment["selector"]
        assert selector.is_api_goal("play chess against computer") is False

    def test_is_api_goal_false_for_insufficient_evidence(self, test_environment):
        selector = test_environment["selector"]
        assert selector.is_api_goal("zzzzzzzzzzzzz") is False
        assert selector.is_api_goal("") is False
        assert selector.is_api_goal(None) is False  # type: ignore


# =============================================================================
# GROUP K: No Direct HTTP Paths (Execution Boundary Enforcement)
# =============================================================================

class TestGroupKNoDirectHttpPaths:
    def test_adapter_acquire_makes_no_http_calls(self, test_environment):
        adapter = test_environment["adapter"]
        with patch("urllib3.PoolManager.request") as mock_req:
            with patch("socket.socket.connect") as mock_sock:
                _ = adapter.acquire("get current weather")
                assert mock_req.call_count == 0
                assert mock_sock.call_count == 0

    def test_service_discover_makes_no_http_calls(self, test_environment):
        service = test_environment["api_service"]
        with patch("urllib3.PoolManager.request") as mock_req:
            with patch("socket.socket.connect") as mock_sock:
                _ = service.discover("get current weather")
                assert mock_req.call_count == 0
                assert mock_sock.call_count == 0

    def test_selector_evaluate_makes_no_http_calls(self, test_environment):
        selector = test_environment["selector"]
        with patch("urllib3.PoolManager.request") as mock_req:
            with patch("socket.socket.connect") as mock_sock:
                _ = selector.evaluate_for_goal("get current weather")
                assert mock_req.call_count == 0
                assert mock_sock.call_count == 0


# =============================================================================
# GROUP L: Policy Integration
# =============================================================================

class TestGroupLPolicyIntegration:
    def test_policy_denied_excluded_from_selection(self, test_environment):
        # Create an operation that policy denies
        denied_op = make_operation(
            operation_id="delete_weather_records",
            method="delete",
            path="/weather/records",
            summary="Delete all weather observations",
            description="Permanently delete recorded station weather records",
        )
        contract = make_contract_record(
            contract_id="contract-weather-del",
            catalog_id="cat-weather",
            operations=[denied_op],
        )
        test_environment["contract_registry"].register(contract)

        # Mock policy engine so delete is explicitly denied
        mock_policy = MagicMock(spec=ApiPolicyEngine)
        mock_policy.evaluate.return_value = ApiPolicyResult(
            policy_allowed=False,
            requires_confirmation=False,
            denial_reason="Deletion prohibited",
        )

        service = ApiCapabilityService(
            execution_engine=test_environment["execution_engine"],
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            policy_engine=mock_policy,
            confirmation_store=test_environment["confirmation_store"],
            credential_manager=test_environment["credential_manager"],
        )
        selector = ApiCapabilitySelector(api_service=service)

        res = selector.evaluate_for_goal("delete weather records")
        assert res.selected is None
        assert len(res.all_options) == 0

    def test_requires_confirmation_propagated_in_capability_option(self, test_environment):
        write_op = make_operation(
            operation_id="post_weather_forecast",
            method="post",
            path="/weather/forecast",
            summary="Post weather forecast update",
            description="Publish updated meteorological predictions",
        )
        contract = make_contract_record(
            contract_id="contract-weather-post",
            catalog_id="cat-weather",
            operations=[write_op],
        )
        test_environment["contract_registry"].register(contract)

        selector = test_environment["selector"]
        res = selector.evaluate_for_goal("post weather forecast update")
        assert res.selected is not None
        assert res.selected.requires_confirmation is True
        assert "confirmation" in res.recommended_next_step.lower()

    def test_policy_side_effect_in_evidence_metadata(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        assert len(items) > 0
        assert items[0].metadata["policy_side_effect"].lower() == "read_only"
        assert items[0].metadata["requires_confirmation"] is False


# =============================================================================
# GROUP M: Credential Safety Across All Models
# =============================================================================

class TestGroupMCredentialSafety:
    def test_no_credential_values_in_evidence_items(self, test_environment):
        adapter = test_environment["adapter"]
        items = adapter.acquire("get current weather")
        for item in items:
            raw = str(item.to_dict()) + str(item.metadata)
            assert "api_key" not in raw or "requires_auth" in raw
            assert "secret_value" not in raw

    def test_no_credential_values_in_discovery_result_to_dict(self, test_environment):
        service = test_environment["api_service"]
        disc = service.discover("get current weather")
        d = disc.to_dict()
        assert "password" not in str(d).lower()
        assert "bearer_token" not in str(d).lower()

    def test_no_credential_values_in_capability_selection(self, test_environment):
        selector = test_environment["selector"]
        res = selector.evaluate_for_goal("get current weather")
        raw = str(res.to_dict())
        assert "secret" not in raw.lower()
        assert "password" not in raw.lower()

    def test_requires_credentials_true_when_security_present(self, test_environment):
        service = test_environment["api_service"]
        op_with_auth = make_operation(
            operation_id="weather_secure",
            security=[SecurityRequirement(scheme_name="api_key", scopes=[])],
        )
        contract = make_contract_record(
            contract_id="contract-sec-test",
            catalog_id="cat-weather",
            operations=[op_with_auth],
        )
        cand = CapabilityCandidate(
            operation=op_with_auth,
            contract=contract,
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )
        reqs = service.get_execution_requirements(cand)
        assert reqs["requires_credentials"] is True
        assert reqs["required_credential_refs"] == ["api_key"]


# =============================================================================
# GROUP N: Failure Handling & Edge Cases
# =============================================================================

class TestGroupNFailureHandling:
    def test_no_catalog_candidates_produces_empty_result(self, test_environment):
        service = test_environment["api_service"]
        res = service.discover("zzzzzzzzzzzzz")
        assert res.insufficient_evidence is True
        assert res.candidates == []
        assert res.top_candidate is None

    def test_unvalidated_contract_excluded_from_candidates(self, test_environment):
        contract_reg = test_environment["contract_registry"]
        invalid_op = make_operation(operation_id="invalid_contract_op", catalog_id="cat-weather")
        invalid_contract = make_contract_record(
            contract_id="contract-invalid",
            catalog_id="cat-weather",
            operations=[invalid_op],
            validation_status=ContractValidationStatus.INVALID,
        )
        contract_reg.register(invalid_contract)

        service = test_environment["api_service"]
        res = service.discover("invalid_contract_op")
        # Should not resolve to invalid contract operation
        op_ids = [c.operation.operation_id for c in res.candidates]
        assert "invalid_contract_op" not in op_ids

    def test_transport_failure_propagates_in_execution_result(self, test_environment):
        failing_transport = MockSecureTransport(should_succeed=False)
        exec_eng = ApiExecutionEngine(
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            credential_manager=test_environment["credential_manager"],
            network_policy=test_environment["network_policy"],
            policy_engine=test_environment["policy_engine"],
            confirmation_store=test_environment["confirmation_store"],
            security_auditor=test_environment["security_auditor"],
            transport=failing_transport,
        )
        service = ApiCapabilityService(
            execution_engine=exec_eng,
            catalog_registry=test_environment["catalog_registry"],
            contract_registry=test_environment["contract_registry"],
            policy_engine=test_environment["policy_engine"],
            confirmation_store=test_environment["confirmation_store"],
            credential_manager=test_environment["credential_manager"],
        )
        cand = CapabilityCandidate(
            operation=test_environment["weather_op"],
            contract=test_environment["weather_contract"],
            score=0.9,
            confidence=MatchConfidence.HIGH,
            match_evidence=[],
        )

        res = service.execute_capability(
            candidate=cand,
            base_url="https://api.weather-safe-test.org/v1",
        )
        assert res.executed is True
        assert res.execution_result is not None
        assert res.execution_result.is_success is False
        assert "Execution failed" in res.outcome_summary

    def test_ambiguity_user_facing_message(self, test_environment):
        contract_reg = test_environment["contract_registry"]
        op2 = make_operation(
            operation_id="get_weather_current",
            summary="Get current weather by city",
            description="Retrieves current temperature and humidity for a specified city",
        )
        contract2 = make_contract_record(
            contract_id="contract-weather-2",
            catalog_id="cat-weather",
            operations=[op2],
        )
        contract_reg.register(contract2)

        selector = test_environment["selector"]
        res = selector.evaluate_for_goal("get current weather by city")
        assert res.is_ambiguous is True
        assert "clarification needed" in res.ambiguity_explanation.lower()
        assert "clarify" in res.recommended_next_step.lower()


# =============================================================================
# GROUP O: Regression Compatibility & Cross-Phase Invariants
# =============================================================================

class TestGroupORegressionCompatibility:
    def test_phase22_invariants_respected(self):
        assert API_DISCOVERY_NEVER_EXECUTES is True
        assert ExternalApiAdapter.API_DISCOVERY_NEVER_EXECUTES is True
        assert ADAPTER_NO_EXEC is True

    def test_knowledge_engine_external_adapter_registration(self, test_environment):
        """Verify ExternalApiAdapter registers into KnowledgeEngine registry externally."""
        from core.knowledge.acquisition.registry import AdapterRegistry

        reg = AdapterRegistry()
        adapter = test_environment["adapter"]
        reg.register(adapter)

        retrieved = reg.get("api")
        assert retrieved is adapter
        assert retrieved.source_name == KnowledgeSource.API.value
        assert retrieved.priority == 40
