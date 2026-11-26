"""
core/uia_worker_supervisor.py
=============================
NEMO Phase 27B.1 (M2) — Supervisor & health monitor for the UIA worker process.

Enforces Phase 27B.0 Q2 lifecycle policy:
  - Single persistent lazy-started worker
  - Recycled after RECYCLE_OP_COUNT (1,000) operations when idle
  - Heartbeat every 2.0s; timeout after 5.0s
  - Resource limits: 256 MB memory, 1,000 handles
  - OperationMonitor tracks in-flight request deadlines and MutationDispatchState
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from core.uia_contracts import (
    MutationDispatchState,
    POST_MUTATION_ARMED_STATES,
)

HEARTBEAT_INTERVAL_S: float = 2.0
HEARTBEAT_TIMEOUT_S: float = 5.0
MEMORY_LIMIT_MB: int = 256
HANDLE_LIMIT: int = 1000
RECYCLE_OP_COUNT: int = 1000


@dataclass(frozen=True)
class WorkerHealthMetrics:
    """Snapshot of worker health and supervision counters."""

    pid: Optional[int]
    alive: bool
    op_count: int
    active_ops: int
    memory_mb: float
    handle_count: int
    last_heartbeat_age_s: Optional[float]
    heartbeat_healthy: bool
    recycle_recommended: bool
    recycle_reason: str = ""


@dataclass
class TrackedOperation:
    """In-flight operation record tracked by OperationMonitor."""

    request_id: str
    operation_type: str
    requires_permit: bool
    deadline_ms: int
    started_monotonic: float = field(default_factory=time.monotonic)
    dispatch_state: MutationDispatchState = MutationDispatchState.RECEIVED
    mutation_dispatched: bool = False

    def transition(self, next_state: MutationDispatchState) -> None:
        self.dispatch_state = next_state
        if next_state in POST_MUTATION_ARMED_STATES:
            self.mutation_dispatched = True

    def is_expired(self, now: Optional[float] = None) -> bool:
        t = time.monotonic() if now is None else now
        return (t - self.started_monotonic) * 1000.0 >= float(self.deadline_ms)


class OperationMonitor:
    """Thread-safe tracker of active UIA operations and hard deadlines."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ops: Dict[str, TrackedOperation] = {}

    def register(
        self,
        request_id: str,
        operation_type: str,
        requires_permit: bool,
        deadline_ms: int,
    ) -> TrackedOperation:
        op = TrackedOperation(
            request_id=request_id,
            operation_type=operation_type,
            requires_permit=requires_permit,
            deadline_ms=deadline_ms,
        )
        with self._lock:
            self._ops[request_id] = op
        return op

    def update_state(self, request_id: str, state: MutationDispatchState) -> None:
        with self._lock:
            op = self._ops.get(request_id)
            if op is not None:
                op.transition(state)

    def get(self, request_id: str) -> Optional[TrackedOperation]:
        with self._lock:
            return self._ops.get(request_id)

    def complete(self, request_id: str) -> Optional[TrackedOperation]:
        with self._lock:
            return self._ops.pop(request_id, None)

    def active_count(self) -> int:
        with self._lock:
            return len(self._ops)

    def snapshot(self) -> Dict[str, TrackedOperation]:
        with self._lock:
            return dict(self._ops)

    def drain_on_crash(self) -> Dict[str, TrackedOperation]:
        """Pop all active operations on worker crash/termination for INDETERMINATE handling."""
        with self._lock:
            crashed = dict(self._ops)
            self._ops.clear()
            return crashed


class UIAWorkerSupervisor:
    """Health, heartbeat, resource-limit, and Q2 recycle policy supervisor."""

    def __init__(
        self,
        *,
        heartbeat_interval_s: float = HEARTBEAT_INTERVAL_S,
        heartbeat_timeout_s: float = HEARTBEAT_TIMEOUT_S,
        memory_limit_mb: int = MEMORY_LIMIT_MB,
        handle_limit: int = HANDLE_LIMIT,
        recycle_op_count: int = RECYCLE_OP_COUNT,
    ) -> None:
        self.heartbeat_interval_s = float(heartbeat_interval_s)
        self.heartbeat_timeout_s = float(heartbeat_timeout_s)
        self.memory_limit_mb = int(memory_limit_mb)
        self.handle_limit = int(handle_limit)
        self.recycle_op_count = int(recycle_op_count)

        self._lock = threading.Lock()
        self._pid: Optional[int] = None
        self._alive: bool = False
        self._op_count: int = 0
        self._last_heartbeat_mono: Optional[float] = None
        self._memory_mb: float = 0.0
        self._handle_count: int = 0
        self.operation_monitor = OperationMonitor()

    def attach_worker(self, pid: int) -> None:
        with self._lock:
            self._pid = int(pid)
            self._alive = True
            self._op_count = 0
            self._last_heartbeat_mono = time.monotonic()
            self._memory_mb = 0.0
            self._handle_count = 0

    def detach_worker(self) -> None:
        with self._lock:
            self._alive = False
            self._pid = None

    def record_heartbeat(
        self,
        *,
        memory_mb: Optional[float] = None,
        handle_count: Optional[int] = None,
        now: Optional[float] = None,
    ) -> None:
        t = time.monotonic() if now is None else now
        with self._lock:
            self._last_heartbeat_mono = t
            if memory_mb is not None:
                self._memory_mb = float(memory_mb)
            if handle_count is not None:
                self._handle_count = int(handle_count)

    def record_operation_completed(self) -> int:
        with self._lock:
            self._op_count += 1
            return self._op_count

    @property
    def op_count(self) -> int:
        with self._lock:
            return self._op_count

    def is_heartbeat_stale(self, now: Optional[float] = None) -> bool:
        with self._lock:
            if not self._alive or self._last_heartbeat_mono is None:
                return False
            t = time.monotonic() if now is None else now
            return (t - self._last_heartbeat_mono) > self.heartbeat_timeout_s

    def sample_process_resources(self) -> Tuple[float, int]:
        """Inspect worker OS memory (RSS MB) and handle count via psutil if alive."""
        with self._lock:
            pid = self._pid
            alive = self._alive
        if not alive or not pid:
            return 0.0, 0
        try:
            import psutil
            proc = psutil.Process(pid)
            mem_mb = proc.memory_info().rss / (1024.0 * 1024.0)
            handles = proc.num_handles() if hasattr(proc, "num_handles") else 0
            with self._lock:
                self._memory_mb = float(mem_mb)
                self._handle_count = int(handles)
            return float(mem_mb), int(handles)
        except Exception:
            with self._lock:
                return self._memory_mb, self._handle_count

    def should_recycle(self) -> Tuple[bool, str]:
        """Return (should_recycle, reason) respecting Q2 idle 1000-op & resource caps."""
        active = self.operation_monitor.active_count()
        with self._lock:
            if not self._alive:
                return False, ""
            if self._memory_mb > float(self.memory_limit_mb) and active == 0:
                return True, f"memory_limit_exceeded:{self._memory_mb:.1f}MB>{self.memory_limit_mb}MB"
            if self._handle_count > self.handle_limit and active == 0:
                return True, f"handle_limit_exceeded:{self._handle_count}>{self.handle_limit}"
            if self._op_count >= self.recycle_op_count and active == 0:
                return True, f"op_recycle_threshold:{self._op_count}>={self.recycle_op_count}"
            return False, ""

    def get_metrics(self, now: Optional[float] = None) -> WorkerHealthMetrics:
        active = self.operation_monitor.active_count()
        t = time.monotonic() if now is None else now
        with self._lock:
            age = None if self._last_heartbeat_mono is None else max(0.0, t - self._last_heartbeat_mono)
            hb_ok = (not self._alive) or (age is not None and age <= self.heartbeat_timeout_s)
            pid = self._pid
            alive = self._alive
            op_count = self._op_count
            mem_mb = self._memory_mb
            handles = self._handle_count

        recycle, reason = self.should_recycle()
        return WorkerHealthMetrics(
            pid=pid,
            alive=alive,
            op_count=op_count,
            active_ops=active,
            memory_mb=round(mem_mb, 2),
            handle_count=handles,
            last_heartbeat_age_s=round(age, 3) if age is not None else None,
            heartbeat_healthy=hb_ok,
            recycle_recommended=recycle,
            recycle_reason=reason,
        )
