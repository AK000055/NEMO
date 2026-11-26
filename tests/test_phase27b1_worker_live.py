"""
tests/test_phase27b1_worker_live.py
===================================
Live Windows IPC, Job Object, MTA COM, Named Events, and Worker Recycling tests
for M2 (`core/uia_worker_client.py` + `core/uia_worker.py`).
"""

from __future__ import annotations

import os
import sys
import time

import psutil
import pytest

from core.cancellation import CancellationToken, EmergencyStop
from core.uia_contracts import (
    UIALocator,
    UIAOperationRequest,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_worker_client import UIAWorkerClient


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live worker tests")


def test_live_worker_lazy_start_pipe_auth_and_discover_windows():
    estop = EmergencyStop()
    client = UIAWorkerClient(emergency_stop=estop)
    try:
        # Lazy start: not running until first execute()
        assert client.is_running is False
        assert client.worker_pid is None

        req = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            arguments={"max_count": 10},
            deadline_ms=5000,
        )
        t0 = time.perf_counter()
        res = client.execute(req, emergency_stop=estop)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert res.status == UIAOperationStatus.SUCCESS, res.error_message
        assert res.verified_state is not None
        assert res.verified_state["operation"] == "discover_windows"
        assert isinstance(res.verified_state["windows"], list)
        assert client.is_running is True
        pid = client.worker_pid
        assert pid is not None and pid != os.getpid()
        assert elapsed_ms < 5000.0

        # Second op reuses persistent worker
        req2 = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            arguments={"max_count": 5},
            deadline_ms=5000,
        )
        res2 = client.execute(req2, emergency_stop=estop)
        assert res2.status == UIAOperationStatus.SUCCESS
        assert client.worker_pid == pid
    finally:
        client.shutdown(graceful=True)
        assert client.is_running is False


def test_live_worker_job_object_kill_on_close_and_emergency_stop_event():
    estop = EmergencyStop()
    client = UIAWorkerClient(emergency_stop=estop)
    try:
        pid = client.ensure_started()
        assert psutil.pid_exists(pid)

        # Verify EmergencyStop named event blocks execution cleanly
        estop.activate(reason="live test estop")
        req = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            deadline_ms=3000,
        )
        res = client.execute(req, emergency_stop=estop)
        assert res.status == UIAOperationStatus.EMERGENCY_STOP
        assert res.may_have_mutated is False

        # Kill via shutdown/Job Object close and verify OS process terminates
        client.kill_worker()
        deadline = time.monotonic() + 2.0
        while psutil.pid_exists(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not psutil.pid_exists(pid)
    finally:
        client.shutdown(graceful=False)


def test_live_worker_recycle_threshold():
    client = UIAWorkerClient(recycle_op_count=2)
    try:
        req1 = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            arguments={"max_count": 3},
        )
        assert client.execute(req1).status == UIAOperationStatus.SUCCESS
        pid1 = client.worker_pid

        req2 = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            arguments={"max_count": 3},
        )
        assert client.execute(req2).status == UIAOperationStatus.SUCCESS
        assert client.worker_pid == pid1

        # 3rd execute triggers recycle before running (op_count == 2 >= recycle_op_count)
        req3 = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
            arguments={"max_count": 3},
        )
        assert client.execute(req3).status == UIAOperationStatus.SUCCESS
        pid2 = client.worker_pid
        assert pid2 is not None and pid2 != pid1
        assert client.worker_generation == 2
    finally:
        client.shutdown(graceful=True)


def test_live_worker_pre_dispatch_cancellation_token():
    client = UIAWorkerClient()
    token = CancellationToken()
    token.cancel("pre-cancel test")
    try:
        req = UIAOperationRequest.create(
            operation_type="discover_windows",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(require_unique=False),
        )
        res = client.execute(req, cancellation_token=token)
        assert res.status == UIAOperationStatus.CANCELLED
        assert res.may_have_mutated is False
    finally:
        client.shutdown(graceful=True)
