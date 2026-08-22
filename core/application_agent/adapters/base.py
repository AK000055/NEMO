"""
core/application_agent/adapters/base.py
=========================================
NEMO Phase 18 -- Application Agent: Adapter Base Class

Defines the ApplicationAdapter ABC that all application adapters must implement.

Architecture:
  - Each adapter hides automation complexity from the planner and executor.
  - Adapters try the highest-priority automation method and fall back gracefully.
  - All public methods return ActionResult (never raise except for programming errors).
  - No secrets, no hardcoded model IDs.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.application_agent.application import AutomationMethod


# =============================================================================
# ActionResult
# =============================================================================

@dataclass
class ActionResult:
    """
    Result of a single adapter action.

    Attributes
    ----------
    success : bool
    message : str
        Human-readable summary.
    data : dict
        Action-specific payload (e.g. {"file_path": "...", "slide_count": 3}).
        MUST NOT contain secrets.
    method_used : AutomationMethod
        Which automation method was actually used.
    latency_s : float
    error : str
        Error message if success is False.
    """
    success:     bool
    message:     str
    data:        Dict[str, Any]     = field(default_factory=dict)
    method_used: AutomationMethod   = AutomationMethod.NONE
    latency_s:   float              = 0.0
    error:       str                = ""

    def __bool__(self) -> bool:
        return self.success

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success":     self.success,
            "message":     self.message,
            "method_used": self.method_used.value,
            "latency_s":   round(self.latency_s, 4),
            "error":       self.error,
            **{k: v for k, v in self.data.items()},
        }

    @classmethod
    def ok(
        cls,
        message: str,
        data: Optional[Dict[str, Any]] = None,
        method: AutomationMethod = AutomationMethod.NONE,
        latency_s: float = 0.0,
    ) -> "ActionResult":
        return cls(success=True, message=message, data=data or {},
                   method_used=method, latency_s=latency_s)

    @classmethod
    def fail(
        cls,
        error: str,
        method: AutomationMethod = AutomationMethod.NONE,
        latency_s: float = 0.0,
    ) -> "ActionResult":
        return cls(success=False, message=error, error=error,
                   method_used=method, latency_s=latency_s)

    @classmethod
    def unavailable(cls, reason: str) -> "ActionResult":
        return cls(
            success=False,
            message=f"UNAVAILABLE: {reason}",
            error=reason,
            method_used=AutomationMethod.NONE,
        )

    def __repr__(self) -> str:
        return (
            f"ActionResult(success={self.success}, "
            f"method={self.method_used.value}, "
            f"latency={self.latency_s:.3f}s)"
        )


# =============================================================================
# ApplicationAdapter ABC
# =============================================================================

class ApplicationAdapter(ABC):
    """
    Abstract base class for all application adapters.

    Each adapter encapsulates all automation logic for one application
    (e.g. WordAdapter, PowerPointAdapter).

    Adapter isolation rule
    ----------------------
    Adapters MUST NOT import or call other adapters.
    Cross-application workflows are orchestrated by ApplicationTaskExecutor.

    Method contract
    ---------------
    All public methods:
      - Accept simple Python types as parameters (str, int, dict, list).
      - Return ActionResult (never raise except for programming errors).
      - Do not log secrets.
      - Complete within reasonable timeouts (adapter should handle timeouts internally).
    """

    #: Human-readable application name
    application_name: str = ""

    #: Which automation methods this adapter attempts, in priority order
    automation_methods: List[AutomationMethod] = []

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        """
        Parameters
        ----------
        config : dict, optional
            Adapter configuration from the application_agent config section.
            MUST NOT contain secrets.
        """
        self._config = config or {}

    # -------------------------------------------------------------------------
    # Lifecycle (optional overrides)
    # -------------------------------------------------------------------------

    def initialize(self) -> None:
        """
        Called once after the adapter is created.
        Override to warm caches, validate dependencies, etc.
        """

    def shutdown(self) -> None:
        """
        Called before the adapter is discarded.
        Override to close COM objects, release resources, etc.
        """

    def is_available(self) -> bool:
        """
        Return True if this adapter can operate on the current system.

        Checks whether required libraries / COM objects / executables exist.
        Must be fast (< 5ms typically).
        """
        return True

    def available_method(self) -> AutomationMethod:
        """
        Return the best automation method available on this system.
        """
        return AutomationMethod.NONE

    # -------------------------------------------------------------------------
    # Common actions (all adapters must implement these)
    # -------------------------------------------------------------------------

    @abstractmethod
    def create(
        self,
        title: str,
        output_path: Optional[str] = None,
        **kwargs: Any,
    ) -> ActionResult:
        """
        Create a new document / presentation / workbook.

        Parameters
        ----------
        title : str
            Document title.
        output_path : str, optional
            Where to save the file.  If None, adapter chooses a temp location.

        Returns
        -------
        ActionResult with data["file_path"] set on success.
        """

    @abstractmethod
    def save(self, file_path: Optional[str] = None) -> ActionResult:
        """
        Save the current document.

        Parameters
        ----------
        file_path : str, optional
            Target path.  If None, saves to the path used in create().

        Returns
        -------
        ActionResult with data["file_path"] set on success.
        """

    @abstractmethod
    def verify(self, file_path: Optional[str] = None, **checks: Any) -> ActionResult:
        """
        Verify that the document meets expected conditions.

        Parameters
        ----------
        file_path : str, optional
            Path to verify.  If None, verifies the current in-memory document.
        **checks : Any
            Adapter-specific verification parameters.

        Returns
        -------
        ActionResult with data["checks"] dict on success.
        """

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _timed(self, fn, *args, method: AutomationMethod = AutomationMethod.NONE, **kwargs):
        """Execute fn(*args, **kwargs) and return (result_or_exception, latency_s, method)."""
        t0 = time.perf_counter()
        try:
            result = fn(*args, **kwargs)
            return result, time.perf_counter() - t0, method
        except Exception as exc:
            return exc, time.perf_counter() - t0, method

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}"
            f"(app={self.application_name!r}, "
            f"available={self.is_available()})"
        )
