"""
core/orchestration_binding_validator.py
=========================================
NEMO Phase 25C-4 — DataBinding Parameter Validation

Validates that DataBinding.target_parameter names are declared
in the resolved API operation contract before allowing external
response data to be injected into downstream step parameters.

SECURITY INVARIANTS:
  UNDECLARED_TARGETS_REJECTED = True
  SECURITY_FIELDS_NEVER_OVERRIDABLE = True
  EXTERNAL_RESPONSE_IS_UNTRUSTED_DATA = True
"""

from __future__ import annotations

import re
from typing import Any, List, Optional, Set

from core.external_api.orchestration_models import DataBinding, ExecutionPlan, PlanStep

# =============================================================================
# Security Invariants
# =============================================================================

UNDECLARED_TARGETS_REJECTED: bool = True
SECURITY_FIELDS_NEVER_OVERRIDABLE: bool = True
EXTERNAL_RESPONSE_IS_UNTRUSTED_DATA: bool = True

# =============================================================================
# Constants & Reserved Names
# =============================================================================

RESERVED_TARGET_NAMES: frozenset[str] = frozenset({
    "authorization",
    "access_token",
    "refresh_token",
    "client_secret",
    "api_key",
    "password",
    "token",
    "private_key",
    "secret",
    "x-api-key",
    "x-auth-token",
    "bearer",
    "credential",
    "host",
    "x-forwarded-host",
    "x-forwarded-for",
})

SAFE_IDENTIFIER_PATTERN: re.Pattern = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_-]{0,127}$")


# =============================================================================
# Exceptions
# =============================================================================

class BindingValidationError(Exception):
    """Raised when a DataBinding fails security validation."""


# =============================================================================
# DataBinding Validator
# =============================================================================

class DataBindingValidator:
    """
    Validates DataBinding target parameters against declared API contract parameters.
    Used before allowing external API response data to be injected into downstream steps.
    """

    def _is_safe_identifier(self, name: str) -> bool:
        """
        Return True only if name matches [a-zA-Z_][a-zA-Z0-9_-]* (max 128 chars).
        Rejects path traversal, null bytes, shell chars, etc.
        """
        if not isinstance(name, str):
            return False
        return bool(SAFE_IDENTIFIER_PATTERN.match(name))

    def _is_reserved(self, name: str) -> bool:
        """Case-insensitive check against RESERVED_TARGET_NAMES."""
        if not isinstance(name, str):
            return False
        return name.lower().strip() in RESERVED_TARGET_NAMES

    def _validate_target_name_syntax_and_reserved(self, target: str, step_id: str) -> None:
        """Validate identifier safety and reserved-name check for a target parameter."""
        if not self._is_safe_identifier(target):
            raise BindingValidationError(
                f"DataBinding target parameter '{target}' in step '{step_id}' "
                f"is not a valid identifier."
            )
        if self._is_reserved(target):
            raise BindingValidationError(
                f"DataBinding target parameter '{target}' in step '{step_id}' "
                f"is a reserved security-sensitive parameter name."
            )

    def validate_binding(
        self,
        binding: DataBinding,
        operation: Optional[Any],  # ApiOperation from contract module
        step: PlanStep,
    ) -> None:
        """
        Validate that binding.target_parameter is:
        1. Not in RESERVED_TARGET_NAMES (case-insensitive)
        2. Declared in the API operation's parameter list (if operation is available)
        3. A valid identifier (no path traversal, no shell injection chars)
        4. Does not conflict with fields that control security or routing

        Raises BindingValidationError on any violation.
        If operation is None (contract unavailable), fail closed (reject).
        """
        target = getattr(binding, "target_parameter", None)
        step_id = getattr(step, "step_id", "unknown")

        if not target or not isinstance(target, str):
            raise BindingValidationError(
                f"DataBinding in step '{step_id}' has missing or empty target_parameter."
            )

        # 1 & 3: Syntax & reserved check
        self._validate_target_name_syntax_and_reserved(target, step_id)

        # If operation is None (contract unavailable), fail closed
        if operation is None:
            raise BindingValidationError(
                f"Operation contract unavailable for step '{step_id}' "
                f"(operation '{getattr(step, 'operation_id', 'unknown')}') — failing closed."
            )

        # 2: Check declared parameters in operation
        declared_params: Set[str] = set()
        op_params = getattr(operation, "parameters", None)
        if op_params:
            for p in op_params:
                name = getattr(p, "name", None)
                if name is None and isinstance(p, dict):
                    name = p.get("name")
                elif name is None and isinstance(p, str):
                    name = p
                if name:
                    declared_params.add(str(name))

        # Also inspect path template parameters in operation.path if available
        op_path = getattr(operation, "path", None)
        if isinstance(op_path, str):
            for match in re.findall(r"\{([a-zA-Z0-9_-]+)\}", op_path):
                declared_params.add(match)

        if target not in declared_params:
            raise BindingValidationError(
                f"DataBinding target parameter '{target}' is not declared in the API operation "
                f"contract for step '{step_id}' (operation '{getattr(operation, 'operation_id', 'unknown')}'). "
                f"Declared parameters: {sorted(declared_params)}"
            )

    def validate_all_bindings(
        self,
        plan: ExecutionPlan,
        contract_registry: Optional[Any] = None,
    ) -> List[BindingValidationError]:
        """
        Validate all DataBindings in a plan. Returns list of errors (empty = all valid).
        If contract_registry is None, validates only reserved-name and syntax checks.
        """
        errors: List[BindingValidationError] = []
        for step in getattr(plan, "steps", []):
            for binding in getattr(step, "data_bindings", []):
                target = getattr(binding, "target_parameter", "")
                step_id = getattr(step, "step_id", "unknown")
                if contract_registry is None:
                    try:
                        self._validate_target_name_syntax_and_reserved(target, step_id)
                    except BindingValidationError as exc:
                        errors.append(exc)
                else:
                    op = self._resolve_operation(contract_registry, step)
                    try:
                        self.validate_binding(binding, op, step)
                    except BindingValidationError as exc:
                        errors.append(exc)
        return errors

    def _resolve_operation(self, contract_registry: Any, step: PlanStep) -> Optional[Any]:
        """Look up ApiOperation in contract_registry for a step."""
        if contract_registry is None:
            return None

        catalog_id = getattr(step, "catalog_id", None)
        operation_id = getattr(step, "operation_id", None)

        # 1. Try get_contract(catalog_id)
        contract = None
        if hasattr(contract_registry, "get_contract") and catalog_id:
            try:
                contract = contract_registry.get_contract(catalog_id)
            except Exception:
                pass

        # 2. Try by_catalog_id(catalog_id)
        if contract is None and hasattr(contract_registry, "by_catalog_id") and catalog_id:
            try:
                contracts = contract_registry.by_catalog_id(catalog_id)
                if contracts:
                    contract = contracts[0]
            except Exception:
                pass

        # 3. Try get(catalog_id)
        if contract is None and hasattr(contract_registry, "get") and catalog_id:
            try:
                contract = contract_registry.get(catalog_id)
            except Exception:
                pass

        # If contract found, resolve operation
        if contract is not None:
            if hasattr(contract, "get_operation") and operation_id:
                try:
                    op = contract.get_operation(operation_id)
                    if op is not None:
                        return op
                except Exception:
                    pass
            for op in getattr(contract, "operations", []):
                if getattr(op, "operation_id", None) == operation_id:
                    return op

        # Direct operation lookup on registry if available
        if hasattr(contract_registry, "get_operation") and operation_id:
            try:
                op = contract_registry.get_operation(operation_id)
                if op is not None:
                    return op
            except Exception:
                pass

        return None
