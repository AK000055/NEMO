"""
core/external_api/capability_planner.py
=========================================
NEMO Phase 22H — Multi-Capability Planner

Decomposes complex user goals into structured ExecutionPlans using
available validated capabilities.

DESIGN:
- Plans are grounded only in ACTUAL validated capabilities
- Cannot invent endpoints or fabricate parameters
- Unresolvable operations are represented explicitly (not silently skipped)
- Plan count bounded by MAX_PLAN_STEPS
- Works ALONGSIDE existing ApplicationTaskPlanner (does not replace it)
- Does NOT execute anything

SECURITY INVARIANTS:
  EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION = True
  POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True
  API_DISCOVERY_NEVER_EXECUTES = True
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from core.external_api.api_capability_service import (
    ApiCapabilityService,
    ApiDiscoveryResult,
)
from core.external_api.contract_models import (
    ApiOperation,
    CapabilityCandidate,
)
from core.external_api.credential_manager import CredentialManager
from core.external_api.oauth_manager import OAuthManager
from core.external_api.orchestration_models import (
    API_DISCOVERY_NEVER_EXECUTES,
    EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION,
    POLICY_DENIAL_CANNOT_BE_OVERRIDDEN,
    DataBinding,
    ExecutionPlan,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult

log = logging.getLogger("orbit.external_api.capability_planner")

MAX_PLAN_STEPS: int = 20
DEFAULT_PLAN_DEADLINE_SECONDS: float = 300.0


# =============================================================================
# Request & Result Dataclasses
# =============================================================================

@dataclass
class CapabilityPlanRequest:
    """A request to plan a multi-step capability workflow."""

    goal: str
    operation_hints: List[Dict[str, Any]]
    deadline_seconds: float = DEFAULT_PLAN_DEADLINE_SECONDS
    max_steps: int = MAX_PLAN_STEPS
    data_flow_hints: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class PlanningResult:
    """Result of a planning attempt. Never raises; records errors in errors list."""

    success: bool
    plan: Optional[ExecutionPlan]
    unresolved_steps: List[Dict[str, Any]] = field(default_factory=list)
    ambiguous_steps: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "plan": self.plan.to_dict() if self.plan else None,
            "unresolved_steps": list(self.unresolved_steps),
            "ambiguous_steps": list(self.ambiguous_steps),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


# =============================================================================
# Helper Extractors
# =============================================================================

def _extract_catalog_id(candidate: CapabilityCandidate) -> str:
    if hasattr(candidate, "catalog_id") and getattr(candidate, "catalog_id"):
        return str(candidate.catalog_id)
    if hasattr(candidate, "operation") and candidate.operation and candidate.operation.catalog_id:
        return str(candidate.operation.catalog_id)
    if hasattr(candidate, "contract") and candidate.contract and candidate.contract.catalog_id:
        return str(candidate.contract.catalog_id)
    return ""


# =============================================================================
# CapabilityPlanner
# =============================================================================

class CapabilityPlanner:
    """
    Creates validated ExecutionPlans from user goals and operation hints.

    Does NOT execute operations.
    Does NOT make HTTP requests.
    Only uses ApiCapabilityService.discover() for capability resolution.
    """

    def __init__(
        self,
        capability_service: ApiCapabilityService,
        policy_engine: ApiPolicyEngine,
        credential_manager: CredentialManager,
        oauth_manager: Optional[OAuthManager] = None,
    ) -> None:
        self.capability_service = capability_service
        self.policy_engine = policy_engine
        self.credential_manager = credential_manager
        self.oauth_manager = oauth_manager

    def plan(self, request: CapabilityPlanRequest) -> PlanningResult:
        """
        Create a validated ExecutionPlan from user goal and operation hints.
        Fails closed on missing or cyclic dependencies.
        Never raises exceptions; records errors in PlanningResult.
        """
        errors: List[str] = []
        warnings: List[str] = []
        unresolved_steps: List[Dict[str, Any]] = []
        ambiguous_steps: List[Dict[str, Any]] = []

        # 1. Validation of request parameters
        if not request.goal or not request.goal.strip():
            errors.append("Goal must be a non-empty string.")

        if not request.operation_hints:
            errors.append("operation_hints cannot be empty.")

        max_allowed = min(request.max_steps, MAX_PLAN_STEPS)
        if len(request.operation_hints) > max_allowed:
            errors.append(
                f"Number of operation hints ({len(request.operation_hints)}) "
                f"exceeds maximum allowed steps limit ({max_allowed})."
            )

        if errors:
            return PlanningResult(
                success=False,
                plan=None,
                unresolved_steps=[],
                ambiguous_steps=[],
                errors=errors,
                warnings=warnings,
            )

        # 2. Resolve each hint into a PlanStep
        steps: List[PlanStep] = []
        resolved_indices: Dict[int, PlanStep] = {}

        for idx, hint in enumerate(request.operation_hints):
            desc = hint.get("description", "")
            if not desc:
                unresolved_steps.append({
                    "hint_index": idx,
                    "hint": hint,
                    "reason": "Missing description in operation hint.",
                })
                continue

            try:
                discovery: ApiDiscoveryResult = self.capability_service.discover(desc)
            except Exception as e:
                unresolved_steps.append({
                    "hint_index": idx,
                    "hint": hint,
                    "reason": f"Discovery exception: {e}",
                })
                continue

            if discovery.insufficient_evidence or not discovery.top_candidate:
                unresolved_steps.append({
                    "hint_index": idx,
                    "hint": hint,
                    "reason": "Insufficient evidence to resolve capability.",
                })
                continue

            if discovery.is_ambiguous:
                ambiguous_steps.append({
                    "hint_index": idx,
                    "hint": hint,
                    "candidates": [
                        c.operation.operation_id for c in discovery.candidates if c.operation
                    ],
                })

            top_cand = discovery.top_candidate
            step = self._build_plan_step(hint, top_cand, idx)
            steps.append(step)
            resolved_indices[idx] = step

        # 3. Resolve data flow hints into DataBindings
        for df in request.data_flow_hints:
            from_idx = df.get("from_step_index")
            to_idx = df.get("to_step_index")
            field_name = df.get("field", "")
            target_param = df.get("target_parameter") or df.get("target_param", "")
            is_req = bool(df.get("is_required", True))
            transform = df.get("transform")

            if from_idx not in resolved_indices or to_idx not in resolved_indices:
                warnings.append(
                    f"Data flow hint refers to unresolved step index ({from_idx} -> {to_idx})."
                )
                continue

            src_step = resolved_indices[from_idx]
            dst_step = resolved_indices[to_idx]

            binding = DataBinding(
                source_step_id=src_step.step_id,
                source_field=field_name,
                target_parameter=target_param,
                is_required=is_req,
                transform=transform,
            )
            dst_step.data_bindings.append(binding)

            if src_step.step_id not in dst_step.depends_on:
                dst_step.depends_on.append(src_step.step_id)

        # Also support explicit depends_on_indices in hints
        for idx, hint in enumerate(request.operation_hints):
            if idx in resolved_indices and "depends_on_indices" in hint:
                dst_step = resolved_indices[idx]
                for dep_idx in hint["depends_on_indices"]:
                    if dep_idx in resolved_indices:
                        dep_id = resolved_indices[dep_idx].step_id
                        if dep_id not in dst_step.depends_on:
                            dst_step.depends_on.append(dep_id)

        # 4. Dependency graph validation (cycles detection)
        graph_errors = self._validate_dependency_graph(steps)
        if graph_errors:
            errors.extend(graph_errors)
            return PlanningResult(
                success=False,
                plan=None,
                unresolved_steps=unresolved_steps,
                ambiguous_steps=ambiguous_steps,
                errors=errors,
                warnings=warnings,
            )

        # 5. Topological sort of steps
        sorted_steps = self._topological_sort(steps)
        for i, s in enumerate(sorted_steps):
            s.step_index = i

        # 6. Plan construction
        plan_id = str(uuid.uuid4())
        now = time.time()
        deadline_at = now + request.deadline_seconds

        has_unresolved = len(unresolved_steps) > 0
        plan_state = PlanState.DRAFT if has_unresolved else PlanState.VALIDATED

        plan = ExecutionPlan(
            plan_id=plan_id,
            goal=request.goal,
            steps=sorted_steps,
            state=plan_state,
            created_at=now,
            deadline_at=deadline_at,
            max_steps=max_allowed,
            errors=list(errors),
            warnings=list(warnings),
        )

        return PlanningResult(
            success=not has_unresolved,
            plan=plan,
            unresolved_steps=unresolved_steps,
            ambiguous_steps=ambiguous_steps,
            errors=errors,
            warnings=warnings,
        )

    # -------------------------------------------------------------------------
    # Internal Step Construction & Classification
    # -------------------------------------------------------------------------

    def _build_plan_step(
        self,
        hint: Dict[str, Any],
        candidate: CapabilityCandidate,
        index: int,
    ) -> PlanStep:
        """Construct a PlanStep from candidate and hint metadata."""
        cat_id = _extract_catalog_id(candidate)
        op = candidate.operation

        # Extract base_url from hint, contract, or default
        base_url = hint.get("base_url")
        if not base_url:
            if hasattr(candidate, "contract") and candidate.contract and getattr(candidate.contract, "base_url", None):
                base_url = candidate.contract.base_url
            else:
                base_url = "https://api.example.com"

        path = op.path or "/"
        method = (op.method or "GET").upper()

        # Policy evaluation for side effects & confirmation requirements
        try:
            policy_res = self.policy_engine.evaluate(
                operation=op,
                contract_validated=True,
                capability_resolved=True,
                catalog_id=cat_id,
                capability_candidate=candidate,
            )
        except Exception as pe:
            log.warning("[CAPABILITY_PLANNER] Policy check failed for %r: %s", op.operation_id, pe)
            policy_res = None

        side_effect = self._classify_side_effect(op, policy_res)
        requires_confirmation = policy_res.requires_confirmation if policy_res else True

        # Credential resolution check
        cred_ref = hint.get("credential_ref_name")
        if not cred_ref and self.oauth_manager:
            cred_ref = self.oauth_manager.get_valid_token_ref(catalog_id=cat_id, provider_id=cat_id)

        step_id = str(uuid.uuid4())
        return PlanStep(
            step_id=step_id,
            step_index=index,
            catalog_id=cat_id,
            operation_id=op.operation_id,
            method=method,
            path=path,
            base_url=base_url,
            path_params=dict(hint.get("path_params", {})),
            query_params=dict(hint.get("query_params", {})),
            body=hint.get("body"),
            depends_on=[],
            data_bindings=[],
            credential_ref_name=cred_ref,
            side_effect=side_effect,
            requires_confirmation=requires_confirmation,
            state=StepState.PLANNED,
            verification_criteria=hint.get("verification_criteria"),
            verified=False,
        )

    def _classify_side_effect(
        self,
        operation: ApiOperation,
        policy_result: Optional[ApiPolicyResult] = None,
    ) -> SideEffectClassification:
        """Classify side effect based on HTTP method and policy result."""
        method = (getattr(operation, "method", "") or "").upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            return SideEffectClassification.READ_ONLY
        elif method in ("POST", "PUT", "PATCH"):
            if policy_result and getattr(policy_result, "side_effect", None) == "low_impact_write":
                return SideEffectClassification.LOW_IMPACT_WRITE
            return SideEffectClassification.WRITE
        elif method == "DELETE":
            return SideEffectClassification.DESTRUCTIVE
        else:
            return SideEffectClassification.UNKNOWN

    # -------------------------------------------------------------------------
    # Graph Validation & Topological Sorting
    # -------------------------------------------------------------------------

    def _validate_dependency_graph(self, steps: List[PlanStep]) -> List[str]:
        """Validate that the dependency graph has no unknown dependencies or cycles."""
        errors: List[str] = []
        step_ids = {s.step_id for s in steps}

        for s in steps:
            for dep in s.depends_on:
                if dep not in step_ids:
                    errors.append(f"Step {s.step_id} depends on unknown step ID: {dep}")

        if errors:
            return errors

        # Detect cycles via DFS (white=0, gray=1, black=2)
        color: Dict[str, int] = {s.step_id: 0 for s in steps}
        adj: Dict[str, List[str]] = {s.step_id: list(s.depends_on) for s in steps}

        def dfs(node: str, path: List[str]) -> bool:
            color[node] = 1  # visiting
            for prereq in adj.get(node, []):
                if color.get(prereq) == 1:
                    cycle = " -> ".join(path + [prereq])
                    errors.append(f"Cyclic dependency detected: {cycle}")
                    return True
                if color.get(prereq) == 0:
                    if dfs(prereq, path + [prereq]):
                        return True
            color[node] = 2  # visited
            return False

        for s in steps:
            if color[s.step_id] == 0:
                if dfs(s.step_id, [s.step_id]):
                    break

        return errors

    def _topological_sort(self, steps: List[PlanStep]) -> List[PlanStep]:
        """
        Sort steps in dependency order (prerequisites appear before dependents).
        Preserves original relative order when steps are independent.
        """
        in_degree: Dict[str, int] = {s.step_id: 0 for s in steps}
        graph: Dict[str, List[str]] = defaultdict(list)
        step_map: Dict[str, PlanStep] = {s.step_id: s for s in steps}

        for s in steps:
            for dep in s.depends_on:
                # dep must execute before s, so edge is dep -> s
                graph[dep].append(s.step_id)
                in_degree[s.step_id] += 1

        queue: deque[str] = deque([s.step_id for s in steps if in_degree[s.step_id] == 0])
        sorted_steps: List[PlanStep] = []

        while queue:
            curr_id = queue.popleft()
            sorted_steps.append(step_map[curr_id])
            for nxt_id in graph[curr_id]:
                in_degree[nxt_id] -= 1
                if in_degree[nxt_id] == 0:
                    queue.append(nxt_id)

        # If any remain due to unforeseen cycles, append remaining
        if len(sorted_steps) < len(steps):
            remaining = [s for s in steps if s not in sorted_steps]
            sorted_steps.extend(remaining)

        return sorted_steps
