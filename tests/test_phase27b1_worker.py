"""
tests/test_phase27b1_worker.py
==============================
Unit and protocol/environment/supervision tests for M2:
  - core/uia_worker_protocol.py
  - core/uia_worker_supervisor.py
  - core/uia_worker.py (environment checks, fail-closed guards)
"""

from __future__ import annotations

import struct
import time

import pytest

from core.uia_contracts import MutationDispatchState
from core.uia_worker import (
    EXIT_DESKTOP_DENIED,
    EXIT_SESSION_ZERO_DENIED,
    EXIT_SYSTEM_INTEGRITY_DENIED,
    SECURITY_MANDATORY_SYSTEM_RID,
    validate_worker_environment,
)
from core.uia_worker_protocol import (
    MAX_FRAME_SIZE,
    MessageType,
    ProtocolError,
    decode_frame,
    encode_frame,
)
from core.uia_worker_supervisor import (
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_TIMEOUT_S,
    MEMORY_LIMIT_MB,
    RECYCLE_OP_COUNT,
    UIAWorkerSupervisor,
)


def test_protocol_encode_decode_round_trip():
    frame = encode_frame(
        MessageType.EXECUTE,
        {"request": {"request_id": "req-1"}, "requires_permit": False},
        msg_id="msg-123",
    )
    (length,) = struct.unpack(">I", frame[:4])
    assert length == len(frame) - 4
    decoded = decode_frame(frame[4:])
    assert decoded["protocol_version"] == "27b1"
    assert decoded["type"] == "EXECUTE"
    assert decoded["msg_id"] == "msg-123"
    assert decoded["payload"]["request"]["request_id"] == "req-1"


def test_protocol_rejects_oversized_and_bad_frames():
    with pytest.raises(ProtocolError):
        decode_frame(b"")
    with pytest.raises(ProtocolError):
        decode_frame(b"x" * (MAX_FRAME_SIZE + 1))
    with pytest.raises(ProtocolError):
        decode_frame(b"{not-json")
    with pytest.raises(ProtocolError):
        decode_frame(b'{"protocol_version":"old","type":"HEARTBEAT","msg_id":"1","payload":{}}')
    with pytest.raises(ProtocolError):
        decode_frame(b'{"protocol_version":"27b1","type":"NO_SUCH_MSG","msg_id":"1","payload":{}}')
    with pytest.raises(ProtocolError):
        encode_frame(MessageType.EXECUTE, {"auth_context": {"binding_id": "leak"}})


def test_worker_environment_fail_closed_checks():
    ok = validate_worker_environment(
        session_id=1,
        winsta_desktop=("WinSta0", "Default"),
        integrity_rid=0x2000,
    )
    assert ok["session_id"] == 1

    with pytest.raises(RuntimeError) as exc0:
        validate_worker_environment(
            session_id=0,
            winsta_desktop=("WinSta0", "Default"),
            integrity_rid=0x2000,
        )
    assert getattr(exc0.value, "exit_code") == EXIT_SESSION_ZERO_DENIED

    with pytest.raises(RuntimeError) as exc_desk:
        validate_worker_environment(
            session_id=1,
            winsta_desktop=("WinSta0", "Winlogon"),
            integrity_rid=0x2000,
        )
    assert getattr(exc_desk.value, "exit_code") == EXIT_DESKTOP_DENIED

    with pytest.raises(RuntimeError) as exc_sys:
        validate_worker_environment(
            session_id=1,
            winsta_desktop=("WinSta0", "Default"),
            integrity_rid=SECURITY_MANDATORY_SYSTEM_RID,
        )
    assert getattr(exc_sys.value, "exit_code") == EXIT_SYSTEM_INTEGRITY_DENIED


def test_supervisor_q2_recycle_and_heartbeat_policies():
    sup = UIAWorkerSupervisor()
    assert sup.heartbeat_interval_s == HEARTBEAT_INTERVAL_S
    assert sup.heartbeat_timeout_s == HEARTBEAT_TIMEOUT_S
    assert sup.memory_limit_mb == MEMORY_LIMIT_MB
    assert sup.recycle_op_count == RECYCLE_OP_COUNT

    sup.attach_worker(12345)
    t0 = time.monotonic()
    sup.record_heartbeat(memory_mb=42.0, handle_count=120, now=t0)
    assert sup.is_heartbeat_stale(now=t0 + 1.0) is False
    assert sup.is_heartbeat_stale(now=t0 + 5.1) is True

    for _ in range(999):
        sup.record_operation_completed()
    assert sup.should_recycle() == (False, "")

    sup.record_operation_completed()
    # Active op blocks recycle until idle
    op = sup.operation_monitor.register("r1", "inspect_window", False, 5000)
    op.transition(MutationDispatchState.VALIDATED)
    assert sup.should_recycle()[0] is False
    sup.operation_monitor.complete("r1")
    should, reason = sup.should_recycle()
    assert should is True
    assert "op_recycle_threshold" in reason
