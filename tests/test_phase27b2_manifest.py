"""
tests/test_phase27b2_manifest.py
===============================
Unit tests for Phase 27B.2 UIAOperationManifest confirmation foundation:
  - UIAManifestStep & UIAOperationManifest creation, validation, immutability
  - Consequential step escalation: Expand(LOW) + Invoke(DANGEROUS) -> overall DANGEROUS + requires_confirmation=True
  - Deterministic ordered SHA-256 compute_fingerprint() (sensitive to step order, args, risk, id)
  - TTL expiry behavior (is_expired)
  - Sanitized to_stage75_metadata() leak check (zero tokens, fingerprints, or raw locators)
  - End-to-end binding with DurableConfirmationStore
"""

from __future__ import annotations

import json
import time

import pytest

from core.durable_confirmation_store import ConsumeOutcome, DurableConfirmationStore
from core.uia_contracts import UIAContractError
from core.uia_manifest import UIAManifestStep, UIAOperationManifest


def test_manifest_single_step_and_immutability():
    step = UIAManifestStep(
        step_index=0,
        operation_type="expand",
        pattern="expand_collapse",
        locator_summary="TreeItem 'File' in Notepad",
        arguments_summary="",
        expected_pre_state={"expand_collapse_state": 0},
        expected_post_state={"expand_collapse_state": 1},
        risk_level="LOW",
    )
    manifest = UIAOperationManifest.create(
        manifest_id="man_001",
        plan_id="plan_001",
        steps=[step],
    )
    assert manifest.validate() is True
    assert manifest.overall_risk_level == "LOW"
    assert manifest.requires_confirmation is False

    with pytest.raises(Exception):
        manifest.overall_risk_level = "DANGEROUS"  # type: ignore[misc]
    with pytest.raises(Exception):
        step.risk_level = "CRITICAL"  # type: ignore[misc]


def test_manifest_multistep_consequential_escalation():
    step_expand = UIAManifestStep(
        step_index=0,
        operation_type="expand",
        pattern="expand_collapse",
        locator_summary="MenuItem 'Actions'",
        expected_pre_state={"expand_collapse_state": 0},
        expected_post_state={"expand_collapse_state": 1},
        risk_level="LOW",
    )
    step_invoke = UIAManifestStep(
        step_index=1,
        operation_type="invoke_element",
        pattern="invoke",
        locator_summary="MenuItem 'Delete Account'",
        risk_level="DANGEROUS",
    )
    manifest = UIAOperationManifest.create(
        manifest_id="man_menu_del",
        plan_id="plan_menu_del",
        steps=[step_expand, step_invoke],
    )
    assert manifest.overall_risk_level == "DANGEROUS"
    assert manifest.requires_confirmation is True

    # Tampered manifest claiming requires_confirmation=False MUST fail validation
    bad_manifest = UIAOperationManifest(
        manifest_id="man_bad",
        plan_id="plan_bad",
        steps=(step_expand, step_invoke),
        overall_risk_level="DANGEROUS",
        requires_confirmation=False,
    )
    with pytest.raises(UIAContractError):
        bad_manifest.validate()

    # Non-contiguous step_index MUST fail validation
    gap_step = UIAManifestStep(
        step_index=2,
        operation_type="invoke_element",
        pattern="invoke",
        locator_summary="MenuItem 'Confirm'",
        risk_level="DANGEROUS",
    )
    with pytest.raises(UIAContractError):
        UIAOperationManifest.create(
            manifest_id="man_gap",
            plan_id="plan_gap",
            steps=[step_expand, gap_step],
        )


def test_manifest_fingerprint_determinism_order_and_ttl(tmp_path):
    s0 = UIAManifestStep(
        step_index=0,
        operation_type="expand",
        pattern="expand_collapse",
        locator_summary="Dropdown 'Theme'",
        risk_level="LOW",
    )
    s1 = UIAManifestStep(
        step_index=1,
        operation_type="toggle",
        pattern="toggle",
        locator_summary="CheckBox 'High Contrast'",
        risk_level="DANGEROUS",
    )
    m1 = UIAOperationManifest.create(manifest_id="m_fp", plan_id="p_fp", steps=[s0, s1], ttl_seconds=60.0)
    m2 = UIAOperationManifest.create(manifest_id="m_fp", plan_id="p_fp", steps=[s0, s1], ttl_seconds=60.0)

    fp1 = m1.compute_fingerprint()
    fp2 = m2.compute_fingerprint()
    assert len(fp1) == 64
    assert fp1 == fp2

    # Swapping step order changes fingerprint
    s0_swapped = UIAManifestStep(
        step_index=0,
        operation_type="toggle",
        pattern="toggle",
        locator_summary="CheckBox 'High Contrast'",
        risk_level="DANGEROUS",
    )
    s1_swapped = UIAManifestStep(
        step_index=1,
        operation_type="expand",
        pattern="expand_collapse",
        locator_summary="Dropdown 'Theme'",
        risk_level="LOW",
    )
    m_swapped = UIAOperationManifest.create(
        manifest_id="m_fp", plan_id="p_fp", steps=[s0_swapped, s1_swapped], ttl_seconds=60.0
    )
    assert m_swapped.compute_fingerprint() != fp1

    # TTL expiry check
    base = 1000.0
    m_ttl = UIAOperationManifest.create(
        manifest_id="m_ttl",
        plan_id="p_ttl",
        steps=[s0, s1],
        ttl_seconds=30.0,
        created_at=base,
    )
    assert m_ttl.is_expired(now=base + 29.9) is False
    assert m_ttl.is_expired(now=base + 30.1) is True

    # Bind manifest fingerprint into DurableConfirmationStore
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    binding_id = "bind_man_fp_1"
    assert store.register(
        binding_id=binding_id,
        plan_id=m1.plan_id,
        step_id=m1.manifest_id,
        operation_fingerprint=fp1,
    ) is True
    assert store.consume(
        binding_id=binding_id,
        plan_id=m1.plan_id,
        step_id=m1.manifest_id,
        operation_fingerprint=m_swapped.compute_fingerprint(),
    ) == ConsumeOutcome.FINGERPRINT_MISMATCH
    assert store.consume(
        binding_id=binding_id,
        plan_id=m1.plan_id,
        step_id=m1.manifest_id,
        operation_fingerprint=fp1,
    ) == ConsumeOutcome.CONSUMED


def test_manifest_stage75_metadata_no_secret_leaks():
    steps = [
        UIAManifestStep(
            step_index=0,
            operation_type="scroll_into_view",
            pattern="scroll_item",
            locator_summary="Settings row 'Auto-Save'",
            risk_level="LOW",
        ),
        UIAManifestStep(
            step_index=1,
            operation_type="set_toggle_state",
            pattern="toggle",
            locator_summary="Toggle 'Auto-Save' -> On",
            arguments_summary="desired_state=1",
            risk_level="DANGEROUS",
        ),
    ]
    manifest = UIAOperationManifest.create(
        manifest_id="man_meta",
        plan_id="plan_meta",
        steps=steps,
        ttl_seconds=90.0,
    )
    fp = manifest.compute_fingerprint()
    meta = manifest.to_stage75_metadata()

    assert meta["manifest_id"] == "man_meta"
    assert meta["step_count"] == 2
    assert meta["overall_risk_level"] == "DANGEROUS"
    assert meta["requires_confirmation"] is True
    assert len(meta["steps"]) == 2

    serialized = json.dumps(meta)
    assert fp not in serialized
    for forbidden in ("operation_fingerprint", "confirmation_token", "binding_id", "runtime_id", "hwnd"):
        assert forbidden not in serialized
