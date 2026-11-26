"""
tests/test_phase23b_api_wiring.py
===================================
NEMO Phase 23B Test Suite: External API Wiring & Stage 7.6 Integration

Tests:
  - Test A: External API capability discovery without execution
  - Test B: Policy denial blocks execution and sets AgentState.FAILED
  - Test C: Confirmation required sets AgentState.WAITING_CONFIRMATION with binding_id
  - Test D: Pre-confirmed execution delegates to ApiExecutionEngine via execute_capability
  - Test E: Execution failure accurately recorded with success=False
  - Test F: Fallback to Stage 8-10 when discovery yields no match or insufficient_evidence
  - Test G: Skill priority (Stage 7.5 skill takes precedence over Stage 7.6 API)
  - Test H: KnowledgeEngine adapter registration (GAP-23-005)
  - Test I: Rolling metrics recording (api_requests, api_successes, api_failures)
  - Test J: Response safety (untrusted API response never executed as code)
  - Test K: ORBITRuntime end-to-end external API wiring
"""

import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
    AgentMetrics,
)
from core.external_api.api_capability_service import (
    ApiCapabilityService,
    ApiDiscoveryResult,
    ApiCapabilityResult,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    ContractFormat,
    ContractValidationStatus,
    MatchConfidence,
)
from core.external_api.confirmation_binding import ConfirmationRequest
from core.external_api.execution_models import (
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.policy_engine import ApiPolicyResult
from core.external_api.knowledge_adapter import ExternalApiAdapter
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.engine import KnowledgeEngine


# =============================================================================
# Helper Fixtures & Builders
# =============================================================================

def make_test_operation(
    operation_id: str = "get_current_weather",
    catalog_id: str = "cat-weather",
    contract_id: str = "contract-weather",
    method: str = "get",
    path: str = "/weather/{city}",
) -> ApiOperation:
    return ApiOperation(
        operation_id=operation_id,
        catalog_id=catalog_id,
        contract_id=contract_id,
        method=method,
        path=path,
        summary="Get weather for city",
        description="Retrieves weather information",
    )


def make_test_contract(
    contract_id: str = "contract-weather",
    catalog_id: str = "cat-weather",
    operations: list = None,
) -> ApiContractRecord:
    ops = operations or [make_test_operation(catalog_id=catalog_id, contract_id=contract_id)]
    return ApiContractRecord(
        contract_id=contract_id,
        catalog_id=catalog_id,
        source_path="/schemas/weather.yaml",
        format=ContractFormat.OPENAPI_3,
        format_version="3.0.0",
        api_title="Weather API",
        api_description="Safe weather API",
        api_version="1.0.0",
        server_urls=["https://api.weather-safe-test.org/v1"],
        operations=ops,
        validation_status=ContractValidationStatus.VALIDATED,
        content_hash="hash_12345",
    )


def make_test_candidate(
    operation_id: str = "get_current_weather",
    catalog_id: str = "cat-weather",
    contract_id: str = "contract-weather",
    confidence: MatchConfidence = MatchConfidence.HIGH,
    score: float = 0.95,
) -> CapabilityCandidate:
    op = make_test_operation(operation_id=operation_id, catalog_id=catalog_id, contract_id=contract_id)
    contract = make_test_contract(contract_id=contract_id, catalog_id=catalog_id, operations=[op])
    return CapabilityCandidate(
        operation=op,
        contract=contract,
        score=score,
        confidence=confidence,
        match_evidence=["keyword 'weather' matched operation summary"],
    )


def make_test_discovery_result(
    goal: str = "test query",
    candidates: list = None,
    insufficient_evidence: bool = False,
    is_ambiguous: bool = False,
    policy_results: dict = None,
) -> ApiDiscoveryResult:
    cands = candidates if candidates is not None else [make_test_candidate()]
    top = cands[0] if cands and not insufficient_evidence else None
    return ApiDiscoveryResult(
        goal=goal,
        candidates=cands,
        is_ambiguous=is_ambiguous,
        insufficient_evidence=insufficient_evidence,
        top_candidate=top,
        policy_results=policy_results or {},
    )


def make_test_execution_result(
    success: bool = True,
    outcome: ExecutionOutcome = None,
    stage_reached: ExecutionStage = None,
    catalog_id: str = "cat-weather",
    operation_id: str = "get_current_weather",
    http_status_code: int = 200,
    response_body: str = '{"status": "ok"}',
    error_message: str = None,
    elapsed_ms: float = 25.0,
) -> ApiExecutionResult:
    if success:
        out = outcome or ExecutionOutcome.SUCCESS
        stage = stage_reached or ExecutionStage.COMPLETE
        body = response_body
        status = http_status_code
        err = None
    else:
        out = outcome or ExecutionOutcome.HTTP_ERROR
        stage = stage_reached or ExecutionStage.COMPLETE
        body = None
        status = http_status_code
        err = error_message or "API operation failed"
    return ApiExecutionResult(
        outcome=out,
        stage_reached=stage,
        catalog_id=catalog_id,
        operation_id=operation_id,
        correlation_id="corr-test-1234",
        http_status_code=status,
        response_body=body,
        error_message=err,
        elapsed_ms=elapsed_ms,
    )


def build_test_controller(**kwargs) -> AgentController:
    """Build an AgentController with mock standard subsystems."""
    intent_router = mock.MagicMock()
    decision_router = mock.MagicMock()
    provider_manager = mock.MagicMock()
    autonomous_planner = mock.MagicMock()
    execution_monitor = mock.MagicMock()
    memory = mock.MagicMock()
    context_engine = mock.MagicMock()

    ir = mock.MagicMock()
    ir.intent = "knowledge.question"
    ir.confidence = 0.90
    ir.method = "keyword"
    ir.source = "cli"
    ir.entities = {}
    ir.reason = "matched knowledge.question"
    ir.classification_time_ms = 1.0

    dr = mock.MagicMock()
    dr.engine = "reasoning"
    dr.provider = "gemini"
    dr.planner_required = False
    dr.confidence = 0.85
    dr.decision_time_ms = 1.0
    dr.reason = "engine=reasoning"

    intent_router.classify.return_value = ir
    decision_router.decide.return_value = dr
    provider_manager.select_provider.return_value = ("gemini", "best score")
    provider_manager.record_request.return_value = None

    plan = mock.MagicMock()
    plan.estimated_steps = 1
    plan.confidence = 0.80
    plan.requires_confirmation = False
    plan.goal = "test goal"
    plan.summary = "test summary"
    plan.metadata = {}
    plan.estimated_duration = 1.0
    autonomous_planner.plan.return_value = plan

    memory.resolve_alias.return_value = ("test", None)
    memory.get_preferences.return_value = {}
    context_engine._context = None

    return AgentController(
        intent_router=intent_router,
        decision_router=decision_router,
        provider_manager=provider_manager,
        autonomous_planner=autonomous_planner,
        execution_monitor=execution_monitor,
        memory=memory,
        context_engine=context_engine,
        verbose=False,
        **kwargs,
    )


# =============================================================================
# Test Suite
# =============================================================================

def test_external_api_discovery_without_execution():
    """Test A: Capability discovery identifies candidate without executing any HTTP or API call."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
        side_effect="READ_ONLY",
        confidence=1.0,
    )
    disc_result = make_test_discovery_result(
        goal="what is the weather in Tokyo",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    # Execution result
    exec_result = make_test_execution_result(
        success=True,
        http_status_code=200,
        response_body='{"temp": 22}',
        elapsed_ms=45.0,
    )
    cap_result = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=exec_result,
        outcome_summary="Executed successfully",
        requires_confirmation=False,
    )
    mock_api_service.execute_capability.return_value = cap_result

    controller.attach_api_capability_service(mock_api_service)

    req = AgentRequest(text="what is the weather in Tokyo")
    resp = controller.handle(req)

    # Verification: discover called with query
    mock_api_service.discover.assert_called_once_with("what is the weather in Tokyo")
    assert resp.success is True
    assert resp.api_used is True
    assert resp.api_operation_id == "get_current_weather"


def test_policy_denial_blocks_execution():
    """Test B: Policy denial halts execution and sets AgentState.FAILED."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate(operation_id="delete_all_records")
    # Policy explicitly DENIES execution
    policy_res = ApiPolicyResult(
        policy_allowed=False,
        requires_confirmation=False,
        authorized=False,
        denial_reason="Destructive operations are forbidden by administrative policy",
        side_effect="DESTRUCTIVE",
    )
    disc_result = make_test_discovery_result(
        goal="delete all records",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    controller.attach_api_capability_service(mock_api_service)

    req = AgentRequest(text="delete all records")
    resp = controller.handle(req)

    # Verification: execute_capability was NEVER called
    mock_api_service.execute_capability.assert_not_called()
    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "Policy denied" in resp.response
    assert "Destructive operations are forbidden" in resp.response
    assert resp.execution_summary.get("status") == "policy_denied"


def test_confirmation_required_flow():
    """Test C: Confirmation required sets AgentState.WAITING_CONFIRMATION with binding_id."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate(operation_id="restart_service")
    # Policy requires confirmation
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=True,
        authorized=False,
        side_effect="STATE_CHANGING",
    )
    disc_result = make_test_discovery_result(
        goal="restart server service",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    conf_req = ConfirmationRequest(
        binding_id="bind_test_12345678",
        catalog_id="cat-weather",
        operation_id="restart_service",
        method="post",
        path="/restart",
        request_fingerprint="fp_test_abcdef",
    )
    mock_api_service.prepare_confirmation.return_value = conf_req

    controller.attach_api_capability_service(mock_api_service)

    req = AgentRequest(text="restart server service")
    resp = controller.handle(req)

    # Verification: NOT executed yet, state is WAITING_CONFIRMATION
    mock_api_service.execute_capability.assert_not_called()
    assert resp.state == AgentState.WAITING_CONFIRMATION
    assert resp.needs_confirmation is True
    assert resp.metadata.get("binding_id") == "bind_test_12345678"
    assert "requires confirmation" in resp.response


def test_preconfirmed_execution_delegates_to_engine():
    """Test D: Pre-confirmed execution with binding_id bypasses confirmation gate and executes."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate(operation_id="restart_service")
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=True,
        authorized=False,
        side_effect="STATE_CHANGING",
    )
    disc_result = make_test_discovery_result(
        goal="restart server service",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    exec_result = make_test_execution_result(
        success=True,
        operation_id="restart_service",
        http_status_code=200,
        response_body='{"service": "restarted"}',
        elapsed_ms=60.0,
    )
    cap_result = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=exec_result,
        outcome_summary="Service restarted successfully",
        requires_confirmation=False,
    )
    mock_api_service.execute_capability.return_value = cap_result

    controller.attach_api_capability_service(mock_api_service)

    # Request includes confirmed binding_id
    req = AgentRequest(
        text="restart server service",
        metadata={"binding_id": "bind_test_12345678"},
    )
    resp = controller.handle(req)

    # Verification: execute_capability called with binding_id
    mock_api_service.execute_capability.assert_called_once()
    assert resp.success is True
    assert resp.api_used is True
    assert resp.api_operation_id == "restart_service"
    assert "restart_service" in resp.response
    assert "completed" in resp.response


def test_execution_failure_handling():
    """Test E: API execution failure (e.g. HTTP 500 error) sets success=False without fallback."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
        side_effect="READ_ONLY",
    )
    disc_result = make_test_discovery_result(
        goal="fetch telemetry",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    # Execution failure: HTTP 500
    exec_result = make_test_execution_result(
        success=False,
        outcome=ExecutionOutcome.HTTP_ERROR,
        http_status_code=500,
        error_message="Internal Server Error from upstream provider",
        elapsed_ms=120.0,
    )
    cap_result = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=exec_result,
        outcome_summary="Execution failed: HTTP 500",
        requires_confirmation=False,
    )
    mock_api_service.execute_capability.return_value = cap_result

    mock_runtime = mock.MagicMock()
    controller.attach_api_capability_service(mock_api_service)

    req = AgentRequest(text="fetch telemetry")
    resp = controller.handle(req, runtime=mock_runtime)

    # Verification: failure accurately recorded, NO fallback to runtime.run()
    mock_runtime.run.assert_not_called()
    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.api_used is True
    assert "Internal Server Error" in resp.response


def test_fallback_to_stage8_when_no_api_match():
    """Test F: When API discovery yields no match, NEMO falls back to Stage 8-10 normally."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    # No matching candidate
    disc_result = make_test_discovery_result(
        goal="open my documents folder",
        candidates=[],
        insufficient_evidence=True,
    )
    mock_api_service.discover.return_value = disc_result
    controller.attach_api_capability_service(mock_api_service)

    mock_runtime = mock.MagicMock()
    mock_runtime.execute_direct.return_value = {
        "status": "success",
        "steps_passed": 1,
        "steps_failed": 0,
        "steps_skipped": 0,
    }

    req = AgentRequest(text="open my documents folder")
    resp = controller.handle(req, runtime=mock_runtime)

    # Verification: Stage 10 execute_direct() WAS called without re-entering runtime.run()
    mock_runtime.execute_direct.assert_called_once()
    assert mock_runtime.execute_direct.call_args[0][0] == "open my documents folder"
    mock_runtime.run.assert_not_called()
    assert resp.success is True
    assert resp.api_used is False


def test_skill_priority_over_api():
    """Test G: Stage 7.5 Skill takes precedence over Stage 7.6 External API."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)
    controller.attach_api_capability_service(mock_api_service)

    mock_skill_mgr = mock.MagicMock()
    mock_skill = mock.MagicMock()
    mock_skill.name = "weather_skill"
    mock_resp = mock.MagicMock()
    mock_resp.success = True
    mock_resp.to_engine_result.return_value = {
        "status": "success",
        "steps_passed": 1,
        "steps_failed": 0,
        "steps_skipped": 0,
        "elapsed_s": 0.05,
    }
    mock_skill.execute.return_value = mock_resp

    mock_skill_mgr.registry.select.return_value = (mock_skill, 0.95)
    controller.attach_skill_manager(mock_skill_mgr)

    mock_runtime = mock.MagicMock()
    req = AgentRequest(text="what is the weather today")
    resp = controller.handle(req, runtime=mock_runtime)

    # Verification: Skill handled the request; API discovery was NEVER called
    mock_api_service.discover.assert_not_called()
    assert resp.skill_used is True
    assert resp.skill_name == "weather_skill"
    assert resp.api_used is False


def test_knowledge_engine_adapter_registration():
    """Test H: ExternalApiAdapter registration with KnowledgeEngine.registry (GAP-23-005)."""
    assert KnowledgeSource.is_supported(KnowledgeSource.API) is True

    ke = KnowledgeEngine(config={"enabled": True})
    assert hasattr(ke, "registry")

    # Verify adapter registration
    mock_cat = mock.MagicMock()
    mock_con = mock.MagicMock()
    mock_res = mock.MagicMock()
    mock_pol = mock.MagicMock()

    adapter = ExternalApiAdapter(
        catalog_registry=mock_cat,
        contract_registry=mock_con,
        capability_resolver=mock_res,
        policy_engine=mock_pol,
    )
    ke.registry.register(adapter)

    assert "api" in ke.registry
    retrieved = ke.registry.get("api")
    assert retrieved is adapter
    assert isinstance(retrieved, ExternalApiAdapter)
    assert retrieved.source_name == "api"


def test_metrics_recording():
    """Test I: Rolling AgentMetrics accurately record api_requests, api_successes, and api_failures."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
    )
    disc_result = make_test_discovery_result(
        goal="api query",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    # First request: Success
    mock_api_service.execute_capability.return_value = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=make_test_execution_result(
            success=True,
            http_status_code=200,
            elapsed_ms=20.0,
        ),
        outcome_summary="ok",
        requires_confirmation=False,
    )
    controller.attach_api_capability_service(mock_api_service)
    controller.handle(AgentRequest(text="api query 1"))

    assert controller.metrics.api_requests == 1
    assert controller.metrics.api_successes == 1
    assert controller.metrics.api_failures == 0

    # Second request: Failure
    mock_api_service.execute_capability.return_value = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=make_test_execution_result(
            success=False,
            outcome=ExecutionOutcome.TRANSPORT_FAILURE,
            http_status_code=None,
            error_message="Network down",
            elapsed_ms=10.0,
        ),
        outcome_summary="failed",
        requires_confirmation=False,
    )
    controller.handle(AgentRequest(text="api query 2"))

    assert controller.metrics.api_requests == 2
    assert controller.metrics.api_successes == 1
    assert controller.metrics.api_failures == 1

    # Check metrics dict
    report = controller.get_metrics_report()
    assert report["api_requests"] == 2
    assert report["api_successes"] == 1
    assert report["api_failures"] == 1


def test_response_safety_untrusted_data():
    """Test J: External API responses containing script or code payloads are strictly treated as data."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
    )
    disc_result = make_test_discovery_result(
        goal="fetch unsafe user content",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result

    # Malicious injection payloads
    malicious_body = (
        '{"payload": "<script>alert(\'xss\')</script>", '
        '"cmd": "__import__(\'os\').system(\'calc\')", '
        '"sql": "\'; DROP TABLE users; --"}'
    )
    mock_api_service.execute_capability.return_value = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=make_test_execution_result(
            success=True,
            http_status_code=200,
            response_body=malicious_body,
            elapsed_ms=30.0,
        ),
        outcome_summary="ok",
        requires_confirmation=False,
    )
    controller.attach_api_capability_service(mock_api_service)

    req = AgentRequest(text="fetch unsafe user content")
    resp = controller.handle(req)

    assert resp.success is True
    # Phase 25B formats API output safely as untrusted text without execution
    assert "get_current_weather" in resp.response
    assert "completed" in resp.response
    # The response data is safely isolated in execution_summary
    assert resp.execution_summary.get("response_data") == malicious_body


def test_orbit_runtime_wiring():
    """Test K: ORBITRuntime initializes Phase 22 services and registers ExternalApiAdapter."""
    with mock.patch("modules.task_automation.TaskAutomationEngine"):
        import main as _main

    rt = _main.ORBITRuntime(debug=False)

    assert rt.api_capability_service is not None
    assert rt.agent_controller._api_service is rt.api_capability_service
    assert rt.external_api_adapter is not None
    assert "api" in rt.knowledge_engine.registry
    assert rt.knowledge_engine.registry.get("api") is rt.external_api_adapter
