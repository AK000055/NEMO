"""
tests/test_phase25c1_wiring.py
==============================
NEMO Phase 25C-1 Test Suite: CapabilityPlanner & OrchestrationEngine Wiring

Tests:
  - Test 1: test_runtime_creates_capability_planner
  - Test 2: test_runtime_creates_orchestration_engine
  - Test 3: test_planner_receives_correct_dependencies
  - Test 4: test_orchestration_engine_receives_correct_dependencies
  - Test 5: test_agent_controller_receives_planner_and_engine
  - Test 6: test_no_duplicate_service_instances
  - Test 7: test_no_http_requests_at_startup
  - Test 8: test_stage_7_6_unchanged
  - Test 9: test_no_multi_step_execution_without_activation
"""

import sys
from pathlib import Path
from unittest import mock

import pytest
import requests
import httpx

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
from core.external_api.capability_planner import CapabilityPlanner
from core.external_api.orchestration_engine import OrchestrationEngine
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    ContractFormat,
    ContractValidationStatus,
    MatchConfidence,
)
from core.external_api.execution_models import (
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.policy_engine import ApiPolicyResult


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

    execution_monitor.execution_count = 0
    context_engine.get_active_context.return_value = mock.MagicMock()
    context_engine.get_active_context.return_value.current_application = None

    ctrl = AgentController(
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
    return ctrl


@pytest.fixture(scope="module")
def runtime():
    """Boot NEMORuntime with minimal task automation mocking."""
    with mock.patch("modules.task_automation.TaskAutomationEngine"):
        import main as _main
        rt = _main.NEMORuntime(debug=False)
        return rt


# =============================================================================
# Tests
# =============================================================================

def test_runtime_creates_capability_planner(runtime):
    """Test 1: Runtime initializes CapabilityPlanner."""
    assert runtime.capability_planner is not None
    assert isinstance(runtime.capability_planner, CapabilityPlanner)


def test_runtime_creates_orchestration_engine(runtime):
    """Test 2: Runtime initializes OrchestrationEngine."""
    assert runtime.orchestration_engine is not None
    assert isinstance(runtime.orchestration_engine, OrchestrationEngine)


def test_planner_receives_correct_dependencies(runtime):
    """Test 3: CapabilityPlanner receives existing runtime dependencies."""
    planner = runtime.capability_planner
    planner_service = getattr(planner, "_capability_service", getattr(planner, "capability_service", None))
    planner_policy = getattr(planner, "_policy_engine", getattr(planner, "policy_engine", None))
    planner_cred = getattr(planner, "_credential_manager", getattr(planner, "credential_manager", None))

    assert planner_service is runtime.api_capability_service
    assert planner_policy is runtime.api_policy_engine
    assert planner_cred is runtime.credential_manager


def test_orchestration_engine_receives_correct_dependencies(runtime):
    """Test 4: OrchestrationEngine receives existing runtime dependencies.

    Phase 25D-4D: execution_engine may be a DispatchIntentEngine wrapper.
    We verify that the underlying real engine is the correct instance.
    """
    engine = runtime.orchestration_engine
    # Phase 25D-4D: execution_engine may be wrapped in DispatchIntentEngine.
    # Accept either the real engine directly or a wrapper whose _real_engine
    # is the expected instance.
    actual_exec = engine.execution_engine
    real_exec = getattr(actual_exec, "_real_engine", actual_exec)
    assert real_exec is runtime.api_execution_engine, (
        f"Expected runtime.api_execution_engine to be the real execution engine"
        f" (possibly wrapped by DispatchIntentEngine), "
        f"got {type(actual_exec).__name__} wrapping {type(real_exec).__name__}"
    )
    assert engine.policy_engine is runtime.api_policy_engine
    assert engine.confirmation_store is runtime.confirmation_store
    assert engine.credential_manager is runtime.credential_manager
    assert engine.security_auditor is runtime.security_auditor


def test_agent_controller_receives_planner_and_engine(runtime):
    """Test 5: AgentController has planner and orchestration engine attached."""
    controller = runtime.agent_controller
    assert controller._capability_planner is runtime.capability_planner
    assert controller._orchestration_engine is runtime.orchestration_engine


def test_no_duplicate_service_instances(runtime):
    """Test 6: Verify dependencies are identical instances, not duplicates or copies."""
    planner = runtime.capability_planner
    planner_service = getattr(planner, "capability_service", getattr(planner, "_capability_service", None))
    assert planner_service is runtime.api_capability_service

    engine = runtime.orchestration_engine
    # Phase 25D-4D: execution_engine may be wrapped in DispatchIntentEngine.
    actual_exec = engine.execution_engine
    real_exec = getattr(actual_exec, "_real_engine", actual_exec)
    assert real_exec is runtime.api_execution_engine, (
        f"No duplicate: expected same api_execution_engine instance inside wrapper, "
        f"got {type(actual_exec).__name__} -> {type(real_exec).__name__}"
    )
    assert engine.policy_engine is runtime.api_policy_engine
    assert engine.confirmation_store is runtime.confirmation_store
    assert engine.credential_manager is runtime.credential_manager
    assert engine.security_auditor is runtime.security_auditor


def test_no_http_requests_at_startup():
    """Test 7: No HTTP requests are made during runtime initialization."""
    with mock.patch("modules.task_automation.TaskAutomationEngine"):
        with mock.patch.object(requests.Session, "send") as mock_req_send:
            with mock.patch.object(httpx.Client, "send") as mock_httpx_send:
                import main as _main
                rt = _main.NEMORuntime(debug=False)
                assert not mock_req_send.called, "requests.Session.send was called during startup"
                assert not mock_httpx_send.called, "httpx.Client.send was called during startup"
                assert rt.capability_planner is not None
                assert rt.orchestration_engine is not None


def test_stage_7_6_unchanged():
    """Test 8: Stage 7.6 operates normally when multi-step components are not attached."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
    )
    disc_result = make_test_discovery_result(
        goal="check weather",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result
    mock_api_service.execute_capability.return_value = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=make_test_execution_result(
            success=True,
            http_status_code=200,
            response_body='{"temp": 72}',
            elapsed_ms=10.0,
        ),
        outcome_summary="Temperature is 72",
        requires_confirmation=False,
    )

    controller.attach_api_capability_service(mock_api_service)

    # Initial controller state: no planner or engine attached
    assert controller._capability_planner is None
    assert controller._orchestration_engine is None

    req = AgentRequest(text="check weather")
    resp = controller.handle(req)

    # Verify Stage 7.6 discovery and execution were called
    mock_api_service.discover.assert_called_once()
    mock_api_service.execute_capability.assert_called_once()
    assert resp.success is True
    assert resp.api_used is True


def test_no_multi_step_execution_without_activation():
    """Test 9: Attached planner and orchestration engine are NOT invoked without multi_step_hints."""
    controller = build_test_controller()
    mock_api_service = mock.MagicMock(spec=ApiCapabilityService)

    candidate = make_test_candidate()
    policy_res = ApiPolicyResult(
        policy_allowed=True,
        requires_confirmation=False,
        authorized=False,
    )
    disc_result = make_test_discovery_result(
        goal="check weather",
        candidates=[candidate],
        policy_results={candidate.operation.operation_id: policy_res},
    )
    mock_api_service.discover.return_value = disc_result
    mock_api_service.execute_capability.return_value = ApiCapabilityResult(
        discovery=disc_result,
        executed=True,
        execution_result=make_test_execution_result(
            success=True,
            http_status_code=200,
            response_body='{"temp": 72}',
            elapsed_ms=10.0,
        ),
        outcome_summary="Temperature is 72",
        requires_confirmation=False,
    )

    controller.attach_api_capability_service(mock_api_service)

    mock_planner = mock.MagicMock(spec=CapabilityPlanner)
    mock_engine = mock.MagicMock(spec=OrchestrationEngine)
    controller.attach_capability_planner(mock_planner)
    controller.attach_orchestration_engine(mock_engine)

    assert controller._capability_planner is mock_planner
    assert controller._orchestration_engine is mock_engine

    # Standard single-step request (no multi_step_hints in metadata)
    req = AgentRequest(text="check weather", metadata={})
    resp = controller.handle(req)

    # Verify standard Stage 7.6 executed
    mock_api_service.discover.assert_called_once()
    mock_api_service.execute_capability.assert_called_once()

    # Multi-step engine must NOT be called
    mock_engine.execute_plan.assert_not_called()
    mock_planner.plan.assert_not_called()
    assert resp.success is True
