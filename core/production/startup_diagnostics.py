"""
NEMO — core/production/startup_diagnostics.py
===============================================
Unified startup health checker.

Called once during ORBITRuntime initialization (non-fatal).
Each subsystem check is independent — failure in one never prevents
other checks from running.

SECURITY: No API keys, tokens, or credentials appear in any
SubsystemHealth report. Provider checks only verify key presence
(via env var name), not key content.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, List, Optional

from core.production.health import HealthStatus, SubsystemHealth, SystemHealth
from core.production.version import NEMO_VERSION

_log = logging.getLogger("orbit.production.startup_diagnostics")


def _check(name: str, fn, version: str = None) -> SubsystemHealth:
    """Run a single subsystem check safely. Never raises."""
    t0 = time.monotonic()
    try:
        result: SubsystemHealth = fn()
        result.latency_ms = (time.monotonic() - t0) * 1000
        if version:
            result.version = version
        return result
    except Exception as exc:
        latency_ms = (time.monotonic() - t0) * 1000
        _log.debug("Startup check '%s' raised: %s", name, exc)
        return SubsystemHealth(
            name=name,
            status=HealthStatus.ERROR,
            message=f"Check raised: {type(exc).__name__}",
            latency_ms=latency_ms,
        )


# ── Individual subsystem checks ───────────────────────────────────────────────

def _check_core() -> SubsystemHealth:
    import sys
    py = sys.version.split()[0]
    major, minor = (int(x) for x in py.split(".")[:2])
    if major < 3 or (major == 3 and minor < 11):
        return SubsystemHealth(
            name="Core / Python",
            status=HealthStatus.DEGRADED,
            message=f"Python {py} — recommend >= 3.11",
        )
    return SubsystemHealth(
        name="Core / Python",
        status=HealthStatus.READY,
        message=f"Python {py}",
    )


def _check_storage(data_dir: Path, log_dir: Path) -> SubsystemHealth:
    issues = []
    for d, label in [(data_dir, "data"), (log_dir, "logs")]:
        if not d.exists():
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                issues.append(f"{label}/ not writable: {exc}")
                continue
        test_file = d / ".nemo_write_test"
        try:
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink()
        except OSError as exc:
            issues.append(f"{label}/ not writable: {exc}")

    if issues:
        return SubsystemHealth(
            name="Storage",
            status=HealthStatus.ERROR,
            message="; ".join(issues),
            error_category="STORAGE_PERMISSION",
        )
    return SubsystemHealth(name="Storage", status=HealthStatus.READY)


def _check_config(runtime: Any) -> SubsystemHealth:
    try:
        cfg = getattr(runtime, "_config", None) or getattr(runtime, "config", None) or {}
        if not cfg:
            return SubsystemHealth(
                name="Configuration",
                status=HealthStatus.DEGRADED,
                message="No configuration loaded; defaults active.",
            )
        from core.production.config_schema import validate_config
        result = validate_config(cfg)
        if result.critical:
            return SubsystemHealth(
                name="Configuration",
                status=HealthStatus.ERROR,
                message=f"{len(result.errors)} critical error(s). Run nemo_config.",
                error_category="CONFIG_INVALID",
            )
        if result.errors or result.warnings:
            return SubsystemHealth(
                name="Configuration",
                status=HealthStatus.DEGRADED,
                message=f"{len(result.warnings)} warning(s). Run nemo_config.",
            )
        return SubsystemHealth(name="Configuration", status=HealthStatus.READY)
    except Exception as exc:
        return SubsystemHealth(
            name="Configuration",
            status=HealthStatus.DEGRADED,
            message=f"Validation unavailable: {type(exc).__name__}",
        )


def _check_agent_controller(runtime: Any) -> SubsystemHealth:
    ac = getattr(runtime, "agent_controller", None)
    if ac is None:
        return SubsystemHealth(
            name="Agent Controller",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    return SubsystemHealth(
        name="Agent Controller",
        status=HealthStatus.READY,
        version=getattr(ac, "VERSION", None),
    )


def _check_skill_registry(runtime: Any) -> SubsystemHealth:
    sm = getattr(runtime, "skill_manager", None)
    if sm is None:
        return SubsystemHealth(
            name="Skill Registry",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    try:
        reg = getattr(sm, "registry", None)
        count = len(reg.list_skills()) if reg and hasattr(reg, "list_skills") else "?"
        return SubsystemHealth(
            name="Skill Registry",
            status=HealthStatus.READY,
            message=f"{count} skill(s) loaded.",
        )
    except Exception:
        return SubsystemHealth(
            name="Skill Registry",
            status=HealthStatus.DEGRADED,
            message="Registry accessible but count unavailable.",
        )


def _check_model_registry(runtime: Any) -> SubsystemHealth:
    mr = getattr(runtime, "model_registry", None)
    if mr is None:
        return SubsystemHealth(
            name="Model Registry",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    try:
        models = mr.list_models()
        return SubsystemHealth(
            name="Model Registry",
            status=HealthStatus.READY,
            message=f"{len(models)} model(s) registered.",
        )
    except Exception:
        return SubsystemHealth(name="Model Registry", status=HealthStatus.READY)


def _check_model_router(runtime: Any) -> SubsystemHealth:
    router = getattr(runtime, "model_router", None)
    if router is None:
        return SubsystemHealth(
            name="Model Router",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    return SubsystemHealth(name="Model Router", status=HealthStatus.READY)


def _check_gemini() -> SubsystemHealth:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return SubsystemHealth(
            name="Gemini",
            status=HealthStatus.UNAVAILABLE,
            message="GEMINI_API_KEY not set. LLM features limited.",
        )
    # Do NOT log or include the key value
    return SubsystemHealth(
        name="Gemini",
        status=HealthStatus.READY,
        message="API key present.",
    )


def _check_nvidia() -> SubsystemHealth:
    key = os.environ.get("NVIDIA_API_KEY", "").strip()
    if not key:
        return SubsystemHealth(
            name="NVIDIA NIM",
            status=HealthStatus.UNAVAILABLE,
            message="NVIDIA_API_KEY not set.",
        )
    return SubsystemHealth(
        name="NVIDIA NIM",
        status=HealthStatus.READY,
        message="API key present.",
    )


def _check_knowledge(runtime: Any) -> SubsystemHealth:
    ke = getattr(runtime, "knowledge_engine", None)
    if ke is None:
        return SubsystemHealth(
            name="Knowledge Engine",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    return SubsystemHealth(name="Knowledge Engine", status=HealthStatus.READY)


def _check_document_intelligence(runtime: Any) -> SubsystemHealth:
    die = getattr(runtime, "document_intelligence_engine", None)
    if die is None:
        return SubsystemHealth(
            name="Document Intelligence",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    return SubsystemHealth(name="Document Intelligence", status=HealthStatus.READY)


def _check_multimodal(runtime: Any) -> SubsystemHealth:
    router = getattr(runtime, "mm_router", None)
    if router is None:
        return SubsystemHealth(
            name="Multimodal",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized or disabled.",
        )
    return SubsystemHealth(name="Multimodal", status=HealthStatus.READY)


def _check_voice(runtime: Any) -> SubsystemHealth:
    ve = getattr(runtime, "voice_engine", None)
    if ve is None:
        return SubsystemHealth(
            name="Voice",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    try:
        status_str = getattr(ve, "status", None)
        if status_str and "unavailable" in str(status_str).lower():
            return SubsystemHealth(
                name="Voice",
                status=HealthStatus.UNAVAILABLE,
                message="Voice engine unavailable.",
            )
    except Exception:
        pass
    return SubsystemHealth(name="Voice", status=HealthStatus.READY)


def _check_user_intelligence(runtime: Any) -> SubsystemHealth:
    le = getattr(runtime, "learning_engine", None)
    if le is None:
        return SubsystemHealth(
            name="User Intelligence",
            status=HealthStatus.UNAVAILABLE,
            message="Not initialized.",
        )
    return SubsystemHealth(name="User Intelligence", status=HealthStatus.READY)


# ── Main entry point ──────────────────────────────────────────────────────────

def run_startup_diagnostics(
    runtime:  Any,
    data_dir: Optional[Path] = None,
    log_dir:  Optional[Path] = None,
) -> SystemHealth:
    """
    Run all startup health checks and return a SystemHealth report.

    Parameters
    ----------
    runtime:
        The ORBITRuntime / NEMORuntime instance.
    data_dir:
        Override for data directory (used in tests).
    log_dir:
        Override for log directory (used in tests).

    Returns
    -------
    SystemHealth
        Always returns a health report. Never raises.
    """
    if data_dir is None:
        from core.production.paths import get_data_dir
        data_dir = get_data_dir()
    if log_dir is None:
        from core.production.paths import get_log_dir
        log_dir = get_log_dir()

    checks: List[SubsystemHealth] = [
        _check("Core / Python",          _check_core),
        _check("Storage",                lambda: _check_storage(data_dir, log_dir)),
        _check("Configuration",          lambda: _check_config(runtime)),
        _check("Agent Controller",       lambda: _check_agent_controller(runtime)),
        _check("Skill Registry",         lambda: _check_skill_registry(runtime)),
        _check("Model Registry",         lambda: _check_model_registry(runtime)),
        _check("Model Router",           lambda: _check_model_router(runtime)),
        _check("Gemini",                 _check_gemini),
        _check("NVIDIA NIM",             _check_nvidia),
        _check("Knowledge Engine",       lambda: _check_knowledge(runtime)),
        _check("Document Intelligence",  lambda: _check_document_intelligence(runtime)),
        _check("Multimodal",             lambda: _check_multimodal(runtime)),
        _check("Voice",                  lambda: _check_voice(runtime)),
        _check("User Intelligence",      lambda: _check_user_intelligence(runtime)),
    ]

    health = SystemHealth.from_subsystems(checks, nemo_version=NEMO_VERSION)
    _log.info(
        "Startup diagnostics complete: %s (%d/%d ready)",
        health.overall.value,
        sum(1 for s in checks if s.status == HealthStatus.READY),
        len(checks),
    )
    return health


def format_startup_banner(health: SystemHealth, first_run: bool = False) -> Optional[str]:
    """
    Return the appropriate startup message based on health and first_run.

    Q3 rules:
      - First run: always show full table
      - Normal + all healthy: return None (no banner)
      - Normal + degraded/error: return concise warning
    """
    if first_run:
        return health.format_table()

    if health.overall == HealthStatus.READY:
        return None  # Healthy: no banner

    return health.format_degraded_warning()
