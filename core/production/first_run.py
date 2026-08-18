"""
NEMO — core/production/first_run.py
=====================================
First-run detection and safe initialization.

On first launch:
  1. Detect required directories.
  2. Create safe directories.
  3. Validate configuration.
  4. Detect available providers (key presence only — no network calls).
  5. Detect optional capabilities (microphone, vision, voice).
  6. Run lightweight subsystem health checks.
  7. Write sentinel file.
  8. Produce setup summary.

Rules:
  - Never automatically send data to cloud providers.
  - Never automatically install anything.
  - Never execute dangerous actions.
  - Provider detection checks env var presence ONLY.
  - SECURITY: Key names are reported, never key values.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger("orbit.production.first_run")

_SENTINEL_FILE = ".initialized"


@dataclass
class FirstRunResult:
    """Result of the first-run initialization process."""
    completed:            bool
    directories_created:  List[str]
    config_valid:         bool
    config_warnings:      List[str]
    providers_detected:   List[str]   # names only, never key values
    capabilities_found:   List[str]
    health_summary:       str
    setup_report:         str

    def format_report(self) -> str:
        return self.setup_report


def is_first_run(data_dir: Optional[Path] = None) -> bool:
    """
    Return True if NEMO has not been initialized on this machine.

    Detection is based on the absence of a sentinel file.
    """
    if data_dir is None:
        from core.production.paths import get_data_dir
        data_dir = get_data_dir()
    sentinel = data_dir / _SENTINEL_FILE
    return not sentinel.exists()


def _mark_initialized(data_dir: Path) -> None:
    """Write the sentinel file to mark NEMO as initialized."""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        sentinel = data_dir / _SENTINEL_FILE
        sentinel.write_text(
            json.dumps({
                "initialized_at": datetime.now(timezone.utc).isoformat(),
                "nemo_version":   _get_version(),
            }, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        _log.warning("Could not write first-run sentinel: %s", exc)


def _get_version() -> str:
    try:
        from core.production.version import NEMO_VERSION
        return NEMO_VERSION
    except Exception:
        return "unknown"


def _detect_providers() -> List[str]:
    """Detect which providers have API keys configured. Never logs key values."""
    detected = []
    checks = [
        ("GEMINI_API_KEY",    "Gemini"),
        ("NVIDIA_API_KEY",    "NVIDIA NIM"),
        ("OPENAI_API_KEY",    "OpenAI"),
        ("ANTHROPIC_API_KEY", "Anthropic Claude"),
    ]
    for env_var, name in checks:
        val = os.environ.get(env_var, "").strip()
        if val:
            detected.append(name)
    return detected


def _detect_capabilities() -> List[str]:
    """
    Detect optional capabilities without network calls or risky imports.
    Returns a list of capability names that appear to be available.
    """
    found = []

    # Voice synthesis (pyttsx3)
    try:
        import importlib.util
        if importlib.util.find_spec("pyttsx3") is not None:
            found.append("text-to-speech (pyttsx3)")
    except Exception:
        pass

    # Edge-TTS
    try:
        import importlib.util
        if importlib.util.find_spec("edge_tts") is not None:
            found.append("text-to-speech (edge-tts)")
    except Exception:
        pass

    # Vision / screenshot
    try:
        import importlib.util
        if importlib.util.find_spec("mss") is not None:
            found.append("screen capture (mss)")
    except Exception:
        pass

    # PIL
    try:
        import importlib.util
        if importlib.util.find_spec("PIL") is not None:
            found.append("image processing (Pillow)")
    except Exception:
        pass

    # Microphone check (sounddevice/pyaudio presence only)
    try:
        import importlib.util
        if importlib.util.find_spec("sounddevice") is not None:
            found.append("audio input (sounddevice)")
    except Exception:
        pass

    return found


def _validate_config_safe() -> tuple:
    """Return (valid: bool, warnings: list[str])."""
    try:
        from core.production.paths import get_config_path
        from core.production.config_schema import validate_config

        config_path = get_config_path()
        if not config_path.exists():
            return False, ["config.json not found. Using all defaults."]

        raw = json.loads(config_path.read_text(encoding="utf-8"))
        result = validate_config(raw)
        return result.ok, result.warnings + result.errors
    except Exception as exc:
        return False, [f"Config validation error: {type(exc).__name__}"]


def run_first_run_setup(
    runtime:  Any = None,
    data_dir: Optional[Path] = None,
) -> FirstRunResult:
    """
    Execute the first-run initialization sequence.

    Safe, read-only probing only. No network calls. No destructive actions.

    Parameters
    ----------
    runtime:
        Optional ORBITRuntime instance (used for health checks).
    data_dir:
        Override for data directory (used in tests).
    """
    if data_dir is None:
        from core.production.paths import get_data_dir
        data_dir = get_data_dir()

    report_lines = [
        "NEMO First-Run Setup",
        "=" * 40,
    ]

    # Step 1+2: Detect and create directories
    from core.production.paths import ensure_directories
    created = ensure_directories()
    report_lines.append(f"\n[1/7] Directories")
    if created:
        for d in created:
            report_lines.append(f"  Created: {d}")
    else:
        report_lines.append("  All directories already exist.")

    # Step 3: Validate config
    config_valid, config_warnings = _validate_config_safe()
    report_lines.append(f"\n[2/7] Configuration: {'OK' if config_valid else 'WARNINGS'}")
    for w in config_warnings[:5]:
        report_lines.append(f"  ! {w}")

    # Step 4: Detect providers
    providers = _detect_providers()
    report_lines.append(f"\n[3/7] Providers detected: {len(providers)}")
    if providers:
        for p in providers:
            report_lines.append(f"  + {p}")
    else:
        report_lines.append("  No API keys found. LLM features unavailable.")
        report_lines.append("  Set keys in .env (see .env.example).")

    # Step 5: Detect capabilities
    caps = _detect_capabilities()
    report_lines.append(f"\n[4/7] Optional capabilities: {len(caps)}")
    for c in caps:
        report_lines.append(f"  + {c}")

    # Step 6: Health check (if runtime available)
    health_summary = "Runtime not available for health check."
    if runtime is not None:
        try:
            from core.production.startup_diagnostics import run_startup_diagnostics
            health = run_startup_diagnostics(runtime, data_dir=data_dir)
            health_summary = f"Overall: {health.overall.value}"
            report_lines.append(f"\n[5/7] Startup health: {health.overall.value}")
        except Exception as exc:
            health_summary = f"Health check skipped: {type(exc).__name__}"
            report_lines.append(f"\n[5/7] Health check skipped.")
    else:
        report_lines.append(f"\n[5/7] Health check: deferred.")

    # Step 7: Write sentinel
    _mark_initialized(data_dir)
    report_lines.append(f"\n[6/7] Initialization complete.")
    report_lines.append(f"\n[7/7] Run `nemo_doctor` for a full diagnostic report.")
    report_lines.append("\n" + "=" * 40)
    report_lines.append("NEMO is ready. Type `help` for available commands.")

    return FirstRunResult(
        completed=True,
        directories_created=created,
        config_valid=config_valid,
        config_warnings=config_warnings,
        providers_detected=providers,
        capabilities_found=caps,
        health_summary=health_summary,
        setup_report="\n".join(report_lines),
    )
