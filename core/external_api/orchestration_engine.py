"""
core/external_api/orchestration_engine.py
==========================================
NEMO Phase 22H — Dependency-Aware Orchestration Engine

Executes multi-step ExecutionPlans with:
- Per-step authorization and confirmation
- Dependency-aware scheduling
- Data handoff between steps
- Failure propagation
- Deadline enforcement
- Infinite-loop prevention

ALL EXECUTION delegates to ApiExecutionEngine — this engine
is a COORDINATOR, not an HTTP client.

SECURITY INVARIANTS:
  ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE = True
  EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION = True
  POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True
  EXECUTED_DOES_NOT_MEAN_VERIFIED = True
  EXTERNAL_CONTENT_IS_UNTRUSTED_DATA = True
  UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE = True
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional, Set

from core.external_api.confirmation_binding import (
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.contract_models import (
    ApiOperation,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.credential_manager import CredentialManager
from core.external_api.execution_engine import ApiExecutionEngine
from core.external_api.execution_models import (
    ApiExecutionRequest,
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.health_tracker import ApiHealthTracker
from core.external_api.oauth_manager import OAuthManager
from core.external_api.oauth_models import OAuthTokenStatus
from core.external_api.orchestration_models import (
    ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE,
    EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION,
    EXECUTED_DOES_NOT_MEAN_VERIFIED,
    EXTERNAL_CONTENT_IS_UNTRUSTED_DATA,
    POLICY_DENIAL_CANNOT_BE_OVERRIDDEN,
    UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE,
    DataBinding,
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult
from core.external_api.security_auditor import (
    SecurityAuditEvent,
    SecurityAuditor,
    SecurityEventType,
)

log = logging.getLogger("orbit.external_api.orchestration_engine")

MAX_CONCURRENT_STEPS: int = 4
MAX_EXECUTION_ITERATIONS: int = 100


# =============================================================================
# Field Extraction Helper (Untrusted Data Navigation)
# =============================================================================

def _extract_field_path(data: Any, path: str) -> Optional[Any]:
    """
    Safely extract a value from a nested dict/list structure by dot-separated path.
    Treats input data strictly as untrusted data; never evals or executes.
    """
    if not path or not data:
        return None
    current = data
    parts = path.split(".")
    for part in parts:
        if isinstance(current, dict):
            if part in current:
                current = current[part]
            else:
                return None
        elif isinstance(current, list):
            try:
                idx = int(part)
                if 0 <= idx < len(current):
                    current = current[idx]
                else:
                    return None
            except ValueError:
                return None
        else:
            return None
    return current


# =============================================================================
# OrchestrationEngine
# =============================================================================

class OrchestrationEngine:
    """
    Executes ExecutionPlans step by step with dependency awareness.

    Coordinates with:
    - ApiExecutionEngine (for ALL HTTP execution)
    - ApiPolicyEngine (per-step policy)
    - ConfirmationStore (per-step confirmation binding)
    - HealthTracker (record observations)
    - SecurityAuditor (emit audit events)

    Does NOT make direct HTTP calls.
    Does NOT skip policy evaluation.
    Does NOT batch-authorize multiple steps.
    """

    ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE: bool = ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE
    EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION: bool = EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION
    POLICY_DENIAL_CANNOT_BE_OVERRIDDEN: bool = POLICY_DENIAL_CANNOT_BE_OVERRIDDEN
    EXECUTED_DOES_NOT_MEAN_VERIFIED: bool = EXECUTED_DOES_NOT_MEAN_VERIFIED
    EXTERNAL_CONTENT_IS_UNTRUSTED_DATA: bool = EXTERNAL_CONTENT_IS_UNTRUSTED_DATA
    UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE: bool = UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE

    def __init__(
        self,
        execution_engine: ApiExecutionEngine,
        policy_engine: ApiPolicyEngine,
        confirmation_store: ConfirmationStore,
        credential_manager: CredentialManager,
        security_auditor: SecurityAuditor,
        health_tracker: Optional[ApiHealthTracker] = None,
        oauth_manager: Optional[OAuthManager] = None,
        contract_registry: Optional[ContractRegistry] = None,
    ) -> None:
        self.execution_engine = execution_engine
        self.policy_engine = policy_engine
        self.confirmation_store = confirmation_store
        self.credential_manager = credential_manager
        self.security_auditor = security_auditor
        self.health_tracker = health_tracker
        self.oauth_manager = oauth_manager
        self.contract_registry = contract_registry

    def execute_plan(self, plan: ExecutionPlan) -> OrchestrationResult:
        """
        Execute an ExecutionPlan.
        Fails closed on deadline exhaustion, policy denial, or missing dependencies.
        Never executes HTTP directly; delegates to ApiExecutionEngine.
        """
        start_time = time.monotonic()
        if plan.started_at is None:
            plan.started_at = time.time()
        plan.state = PlanState.EXECUTING

        iteration = 0

        while not plan.is_complete():
            iteration += 1

            # Loop safety: prevent infinite loops
            if iteration > MAX_EXECUTION_ITERATIONS:
                plan.state = PlanState.FAILED
                plan.errors.append("Execution iteration limit exceeded (infinite loop prevention).")
                for s in plan.steps:
                    if s.state in (StepState.PLANNED, StepState.VALIDATED, StepState.AWAITING_CONFIRMATION, StepState.AUTHORIZED):
                        s.state = StepState.FAILED
                        s.error_message = "Cancelled due to execution iteration limit."
                break

            # Deadline enforcement
            if plan.is_deadline_exceeded():
                plan.state = PlanState.DEADLINE_EXHAUSTED
                plan.errors.append("Plan deadline exceeded.")
                for s in plan.steps:
                    if s.state in (StepState.PLANNED, StepState.VALIDATED, StepState.AWAITING_CONFIRMATION, StepState.AUTHORIZED):
                        s.state = StepState.CANCELLED
                        s.error_message = "Cancelled due to plan deadline expiration."
                break

            ready_steps = plan.get_ready_steps()

            # If no steps ready but plan is not complete, check for deadlock or blocked states
            if not ready_steps:
                if plan.is_complete():
                    break
                # Check if any steps are waiting for confirmation
                awaiting = [s for s in plan.steps if s.state == StepState.AWAITING_CONFIRMATION]
                if awaiting:
                    # Plan is blocked waiting for human confirmation
                    plan.state = PlanState.PARTIALLY_AUTHORIZED
                    break

                # Deadlock detected: remaining steps cannot proceed
                plan.state = PlanState.FAILED
                plan.errors.append("Deadlock detected: unresolved dependencies or failed prerequisites.")
                for s in plan.steps:
                    if s.state in (StepState.PLANNED, StepState.VALIDATED):
                        s.state = StepState.DEPENDENCY_FAILED
                        s.error_message = "Deadlock: dependency was never satisfied."
                break

            # Bound concurrency to MAX_CONCURRENT_STEPS
            batch = ready_steps[:MAX_CONCURRENT_STEPS]

            authorized_steps: List[PlanStep] = []
            for step in batch:
                # Duplicate prevention: never re-execute already dispatched/verified steps
                if step.state in (
                    StepState.DISPATCHED,
                    StepState.RESPONSE_RECEIVED,
                    StepState.RESPONSE_VALIDATED,
                    StepState.RESULT_VERIFIED,
                ):
                    continue

                is_authorized = self._authorize_step(step, plan)
                if is_authorized:
                    authorized_steps.append(step)

            if not authorized_steps:
                # None authorized in this pass; if awaiting confirmation, pause execution
                if any(s.state == StepState.AWAITING_CONFIRMATION for s in batch):
                    plan.state = PlanState.PARTIALLY_AUTHORIZED
                    break
                # If all failed or denied, loop will continue to process completions or exit
                continue

            # Execute authorized steps in parallel (up to MAX_CONCURRENT_STEPS)
            if len(authorized_steps) == 1:
                self._dispatch_and_finalize_step(authorized_steps[0], plan)
            else:
                max_workers = min(len(authorized_steps), MAX_CONCURRENT_STEPS)
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = [
                        executor.submit(self._dispatch_and_finalize_step, s, plan)
                        for s in authorized_steps
                    ]
                    concurrent.futures.wait(futures)

        # Finalize plan state
        plan.completed_at = time.time()
        elapsed_ms = (time.monotonic() - start_time) * 1000.0

        completed_count = sum(1 for s in plan.steps if s.state in (StepState.RESULT_VERIFIED, StepState.RESPONSE_VALIDATED))
        failed_count = sum(1 for s in plan.steps if s.state in (StepState.FAILED, StepState.DEPENDENCY_FAILED))
        cancelled_count = sum(1 for s in plan.steps if s.state == StepState.CANCELLED)
        ambiguous_count = sum(1 for s in plan.steps if s.state == StepState.AMBIGUOUS)

        if plan.state not in (PlanState.DEADLINE_EXHAUSTED, PlanState.CANCELLED, PlanState.PARTIALLY_AUTHORIZED):
            if completed_count == len(plan.steps) and len(plan.steps) > 0:
                plan.state = PlanState.COMPLETED
            elif failed_count > 0:
                if completed_count > 0:
                    plan.state = PlanState.PARTIALLY_COMPLETED
                else:
                    plan.state = PlanState.FAILED
            elif cancelled_count > 0:
                plan.state = PlanState.CANCELLED
            elif ambiguous_count > 0:
                plan.state = PlanState.FAILED

        # Build safe step summaries (no credentials)
        step_summaries = []
        for s in plan.steps:
            summary = {
                "step_id": s.step_id,
                "step_index": s.step_index,
                "operation_id": s.operation_id,
                "state": s.state.value if isinstance(s.state, StepState) else str(s.state),
                "verified": s.verified,
                "error_message": self.security_auditor.sanitize_text(s.error_message or "") if s.error_message else None,
            }
            if s.execution_result:
                summary["http_status_code"] = s.execution_result.http_status_code
                summary["elapsed_ms"] = s.execution_result.elapsed_ms
            step_summaries.append(summary)

        err_summary = "; ".join(plan.errors) if plan.errors else ""
        if not err_summary and failed_count > 0:
            err_summary = f"{failed_count} step(s) failed during execution."

        outcome_desc = (
            f"Execution finished in state {plan.state.value}: "
            f"{completed_count}/{len(plan.steps)} steps verified, {failed_count} failed."
        )

        return OrchestrationResult(
            plan_id=plan.plan_id,
            goal=plan.goal,
            final_state=plan.state,
            steps_total=len(plan.steps),
            steps_completed=completed_count,
            steps_failed=failed_count,
            steps_cancelled=cancelled_count,
            steps_ambiguous=ambiguous_count,
            step_results=step_summaries,
            error_summary=self.security_auditor.sanitize_text(err_summary),
            outcome_description=outcome_desc,
            elapsed_ms=elapsed_ms,
        )

    def cancel_plan(self, plan: ExecutionPlan, reason: str) -> OrchestrationResult:
        """Cancel all non-started steps and mark plan as CANCELLED."""
        safe_reason = self.security_auditor.sanitize_text(reason)
        for s in plan.steps:
            if s.state in (
                StepState.PLANNED,
                StepState.VALIDATED,
                StepState.AWAITING_CONFIRMATION,
                StepState.AUTHORIZED,
            ):
                s.state = StepState.CANCELLED
                s.error_message = f"Plan cancelled: {safe_reason}"

        plan.state = PlanState.CANCELLED
        plan.completed_at = time.time()
        plan.warnings.append(f"Plan cancelled: {safe_reason}")

        completed_count = sum(1 for s in plan.steps if s.state in (StepState.RESULT_VERIFIED, StepState.RESPONSE_VALIDATED))
        failed_count = sum(1 for s in plan.steps if s.state in (StepState.FAILED, StepState.DEPENDENCY_FAILED))
        cancelled_count = sum(1 for s in plan.steps if s.state == StepState.CANCELLED)
        ambiguous_count = sum(1 for s in plan.steps if s.state == StepState.AMBIGUOUS)

        step_summaries = [
            {
                "step_id": s.step_id,
                "step_index": s.step_index,
                "operation_id": s.operation_id,
                "state": s.state.value,
                "verified": s.verified,
                "error_message": s.error_message,
            }
            for s in plan.steps
        ]

        return OrchestrationResult(
            plan_id=plan.plan_id,
            goal=plan.goal,
            final_state=PlanState.CANCELLED,
            steps_total=len(plan.steps),
            steps_completed=completed_count,
            steps_failed=failed_count,
            steps_cancelled=cancelled_count,
            steps_ambiguous=ambiguous_count,
            step_results=step_summaries,
            error_summary="",
            outcome_description=f"Plan cancelled: {safe_reason}",
            elapsed_ms=0.0,
        )

    # -------------------------------------------------------------------------
    # Per-Step Authorization & Confirmation
    # -------------------------------------------------------------------------

    def _authorize_step(self, step: PlanStep, plan: ExecutionPlan) -> bool:
        """
        Evaluate policy and check confirmation binding for this step's current parameters.
        Returns True if authorized to dispatch immediately, False otherwise.
        """
        op = None
        if self.contract_registry:
            contract = self.contract_registry.get_contract(step.catalog_id)
            if contract:
                op = contract.get_operation(step.operation_id)

        if op is None:
            op = ApiOperation(
                operation_id=step.operation_id,
                catalog_id=step.catalog_id,
                contract_id="",
                method=step.method.lower(),
                path=step.path,
                parameters=[],
                security=[],
            )

        try:
            pol_res = self.policy_engine.evaluate(
                operation=op,
                contract_validated=True,
                capability_resolved=True,
                catalog_id=step.catalog_id,
            )
        except Exception as pe:
            step.state = StepState.FAILED
            step.error_message = f"Policy evaluation error: {self.security_auditor.sanitize_text(str(pe))}"
            self._propagate_failure(step, plan)
            return False

        if not pol_res.policy_allowed:
            step.state = StepState.FAILED
            step.error_message = f"Policy denied: {pol_res.denial_reason}"
            self.security_auditor.emit(
                SecurityAuditEvent(
                    event_type=SecurityEventType.POLICY_DENIED,
                    catalog_id=step.catalog_id,
                    operation_id=step.operation_id,
                    denial_reason=pol_res.denial_reason,
                )
            )
            self._propagate_failure(step, plan)
            return False

        requires_confirmation = (
            step.requires_confirmation
            or pol_res.requires_confirmation
            or step.side_effect in (SideEffectClassification.DESTRUCTIVE, SideEffectClassification.WRITE)
        )

        if not requires_confirmation:
            step.state = StepState.AUTHORIZED
            return True

        # Fingerprint computation with current parameter values
        fingerprint = compute_request_fingerprint(
            method=step.method,
            path=step.path,
            params=step.query_params,
            body=step.body,
        )

        if not step.confirmation_binding_id:
            cb = self.confirmation_store.create(
                catalog_id=step.catalog_id,
                operation_id=step.operation_id,
                method=step.method,
                path=step.path,
                request_fingerprint=fingerprint,
                policy_result_snapshot=pol_res.to_dict(),
            )
            step.confirmation_binding_id = cb.binding_id
            step.state = StepState.AWAITING_CONFIRMATION
            self.security_auditor.emit(
                SecurityAuditEvent(
                    event_type=SecurityEventType.CONFIRMATION_REQUIRED,
                    catalog_id=step.catalog_id,
                    operation_id=step.operation_id,
                    details={"binding_id": cb.binding_id},
                )
            )
            return False

        cb = self.confirmation_store.get(step.confirmation_binding_id)
        if not cb:
            # Recreate binding
            cb = self.confirmation_store.create(
                catalog_id=step.catalog_id,
                operation_id=step.operation_id,
                method=step.method,
                path=step.path,
                request_fingerprint=fingerprint,
                policy_result_snapshot=pol_res.to_dict(),
            )
            step.confirmation_binding_id = cb.binding_id
            step.state = StepState.AWAITING_CONFIRMATION
            return False

        if not cb.confirmed or cb.cancelled or cb.is_expired():
            step.state = StepState.AWAITING_CONFIRMATION
            return False

        # Invariant: If parameters changed since confirmation, re-evaluation required!
        if cb.request_fingerprint != fingerprint:
            log.warning(
                "[ORCH_ENGINE] Parameter fingerprint changed after confirmation for step %s: requiring re-confirmation",
                step.step_id,
            )
            new_cb = self.confirmation_store.create(
                catalog_id=step.catalog_id,
                operation_id=step.operation_id,
                method=step.method,
                path=step.path,
                request_fingerprint=fingerprint,
                policy_result_snapshot=pol_res.to_dict(),
            )
            step.confirmation_binding_id = new_cb.binding_id
            step.state = StepState.AWAITING_CONFIRMATION
            return False

        step.state = StepState.AUTHORIZED
        return True

    # -------------------------------------------------------------------------
    # Execution & Result Processing
    # -------------------------------------------------------------------------

    def _dispatch_and_finalize_step(self, step: PlanStep, plan: ExecutionPlan) -> None:
        """Dispatch step to ApiExecutionEngine and process response."""
        result = self._execute_step(step)
        step.execution_result = result

        if result.outcome == ExecutionOutcome.SUCCESS:
            step.state = StepState.RESPONSE_RECEIVED
            valid = self._validate_step_result(step, result)
            if valid:
                step.state = StepState.RESPONSE_VALIDATED
                step.verified = True
                step.state = StepState.RESULT_VERIFIED

                # Extract untrusted output data and pass to downstream data bindings
                output_data = self._extract_outputs(step, result)
                step.resolved_output = output_data
                self._resolve_data_bindings(step, plan)
            else:
                step.state = StepState.FAILED
                step.error_message = "Step response validation failed."
                self._propagate_failure(step, plan)

        elif result.outcome == ExecutionOutcome.TIMEOUT:
            step.state = StepState.AMBIGUOUS
            step.error_message = "Step timed out after dispatch (ambiguous state)."
            self._propagate_failure(step, plan)
        else:
            step.state = StepState.FAILED
            step.error_message = result.error_message or f"Execution failed with outcome: {result.outcome.value}"
            self._propagate_failure(step, plan)

        # Record health observation
        if self.health_tracker:
            try:
                self.health_tracker.record_execution_result(result)
            except Exception as he:
                log.debug("[ORCH_ENGINE] Health observation record failed: %s", he)

    def _execute_step(self, step: PlanStep) -> ApiExecutionResult:
        """Build ApiExecutionRequest and delegate to ApiExecutionEngine."""
        step.state = StepState.DISPATCHED

        # Resolve credential reference (OAuth or static)
        cred_ref = step.credential_ref_name
        if self.oauth_manager:
            status = self.oauth_manager.get_token_status(step.catalog_id, step.catalog_id)
            if status in (OAuthTokenStatus.EXPIRED, OAuthTokenStatus.MISSING, OAuthTokenStatus.REAUTH_REQUIRED):
                return ApiExecutionResult(
                    outcome=ExecutionOutcome.CREDENTIAL_MISSING,
                    stage_reached=ExecutionStage.CREDENTIAL_RESOLVED,
                    catalog_id=step.catalog_id,
                    operation_id=step.operation_id,
                    correlation_id=str(uuid.uuid4()),
                    error_message=f"OAuth credential status is '{status.value}' — valid token unavailable.",
                )
            valid_oauth_ref = self.oauth_manager.get_valid_token_ref(step.catalog_id, step.catalog_id)
            if valid_oauth_ref:
                cred_ref = valid_oauth_ref

        req = ApiExecutionRequest(
            catalog_id=step.catalog_id,
            operation_id=step.operation_id,
            method=step.method,
            path=step.path,
            base_url=step.base_url,
            path_params={str(k): str(v) for k, v in step.path_params.items()},
            query_params=dict(step.query_params),
            body=step.body,
            credential_ref_name=cred_ref,
            binding_id=step.confirmation_binding_id,
        )

        return self.execution_engine.execute(req)

    def _validate_step_result(self, step: PlanStep, result: ApiExecutionResult) -> bool:
        """Validate execution result. Executed does NOT mean verified."""
        if result.outcome != ExecutionOutcome.SUCCESS:
            return False
        if result.stage_reached != ExecutionStage.COMPLETE:
            return False
        if result.http_status_code is not None and result.http_status_code >= 400:
            return False
        return True

    def _extract_outputs(self, step: PlanStep, result: ApiExecutionResult) -> Dict[str, Any]:
        """
        Extract output fields from response for data bindings.
        Treats external response strictly as UNTRUSTED DATA.
        Does NOT execute text as instructions (prompt injection prevention).
        """
        if not result.response_body:
            return {}

        try:
            parsed = json.loads(result.response_body)
            if isinstance(parsed, dict):
                return parsed
            elif isinstance(parsed, list):
                return {"items": parsed}
        except Exception:
            pass

        return {"raw_text": result.response_body}

    def _resolve_data_bindings(self, completed_step: PlanStep, plan: ExecutionPlan) -> None:
        """
        Inject resolved outputs from completed_step into dependent steps.
        Does not pass credentials between steps.
        """
        for dependent in plan.steps:
            for binding in dependent.data_bindings:
                if binding.source_step_id == completed_step.step_id:
                    val = _extract_field_path(completed_step.resolved_output, binding.source_field)
                    if val is None:
                        if binding.is_required:
                            dependent.state = StepState.FAILED
                            dependent.error_message = (
                                f"Required output '{binding.source_field}' was missing "
                                f"from step '{completed_step.step_id}' output."
                            )
                            self._propagate_failure(dependent, plan)
                            continue
                    else:
                        # Optional safe transform
                        if binding.transform:
                            try:
                                if binding.transform == "str":
                                    val = str(val)
                                elif binding.transform == "int":
                                    val = int(val)
                                elif binding.transform == "float":
                                    val = float(val)
                            except Exception:
                                pass

                        # Prompt injection prevention: data is placed ONLY into declared parameter slots
                        # It is never executed or interpreted as instructions
                        target = binding.target_parameter
                        if "{" + target + "}" in dependent.path or target in dependent.path_params:
                            dependent.path_params[target] = str(val)
                        elif dependent.body is not None and isinstance(dependent.body, dict) and target in dependent.body:
                            dependent.body[target] = val
                        else:
                            dependent.query_params[target] = val

    def _propagate_failure(self, failed_step: PlanStep, plan: ExecutionPlan) -> None:
        """Recursively mark all steps depending on failed_step as DEPENDENCY_FAILED."""
        failed_ids = {failed_step.step_id}
        changed = True

        while changed:
            changed = False
            for s in plan.steps:
                if s.state in (StepState.PLANNED, StepState.VALIDATED, StepState.AWAITING_CONFIRMATION, StepState.AUTHORIZED):
                    if any(dep in failed_ids for dep in s.depends_on):
                        s.state = StepState.DEPENDENCY_FAILED
                        s.error_message = f"Prerequisite step failed: {list(failed_ids)}"
                        failed_ids.add(s.step_id)
                        changed = True
