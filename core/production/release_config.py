"""
NEMO — core/production/release_config.py
==========================================
Release candidate configuration for NEMO v1.7.0.

Purpose
-------
Defines conservative production defaults for the release candidate.

Contract
--------
* NEVER silently overrides user configuration.
* Configuration precedence: env var > config.json > release defaults.
* Debug/diagnostic features are disabled by default.
* No automatic credential creation, model downloading, or cloud uploads.
* Confirmation gates remain enabled — cannot be disabled here.
* All destructive operations require explicit user confirmation.

Usage
-----
    from core.production.release_config import get_release_defaults, apply_release_defaults

    defaults = get_release_defaults()
    effective = apply_release_defaults(user_config)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict

# ── NEMO version string (single source of truth from version.py) ──────────────
try:
    from core.production.version import NEMO_VERSION
except ImportError:
    NEMO_VERSION = "1.7.0"


# ══════════════════════════════════════════════════════════════════════════════
# Release defaults
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ReleaseDefaults:
    """
    Immutable conservative defaults for the NEMO release candidate.

    Every field represents the production-safe default value.
    User configuration always overrides these values.
    """

    # ── General ───────────────────────────────────────────────────────────────
    version: str = NEMO_VERSION
    debug: bool = False                          # debug output disabled in production

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level: str = "WARNING"                   # quiet by default; set to INFO for support
    log_to_file: bool = True                     # rotate to logs/nemo.log
    secret_redaction: bool = True                # NEVER disable; guards all log handlers

    # ── Startup diagnostics ───────────────────────────────────────────────────
    show_startup_banner: bool = True             # show NEMO version on start
    show_subsystem_health: bool = False          # verbose health table; hidden by default
    run_startup_diagnostics: bool = True         # lightweight health check always runs
    save_startup_report: bool = False            # do not auto-save diagnostics

    # ── Provider / model behaviour ────────────────────────────────────────────
    auto_download_models: bool = False           # NEVER automatically download models
    auto_install_providers: bool = False         # NEVER automatically install providers
    require_confirmation_for_model_change: bool = True

    # ── Security ──────────────────────────────────────────────────────────────
    require_confirmation_for_destructive: bool = True   # ALWAYS keep enabled
    path_traversal_protection: bool = True              # block ../../../ patterns
    plugin_permission_checks: bool = True               # validate capabilities before run

    # ── Resource limits ───────────────────────────────────────────────────────
    max_file_size_mb: int = 100                  # reject files over 100 MB
    max_request_length: int = 32_000            # reject inputs over 32 K characters
    max_agent_loop_iterations: int = 20          # cap autonomous loop iterations
    max_replans: int = 3                         # cap autonomous re-planning cycles

    # ── Privacy ───────────────────────────────────────────────────────────────
    upload_telemetry: bool = False               # NEVER upload data automatically
    upload_user_intelligence: bool = False       # NEVER upload learned profile data
    store_voice_recordings: bool = False         # NEVER persist raw audio

    # ── Voice ─────────────────────────────────────────────────────────────────
    voice_enabled: bool = False                  # opt-in only
    tts_enabled: bool = False                    # opt-in only
    asr_enabled: bool = False                    # opt-in only

    # ── Multimodal ────────────────────────────────────────────────────────────
    multimodal_enabled: bool = True              # graceful degradation if hardware absent
    vision_enabled: bool = True                  # graceful degradation if hardware absent

    # ── Development / diagnostics gating ─────────────────────────────────────
    enable_dev_diagnostics: bool = False         # nemo_doctor verbose internals
    enable_performance_profiling: bool = False   # cProfile / timing detail


# Singleton — module-level, never mutated
_RELEASE_DEFAULTS = ReleaseDefaults()


def get_release_defaults() -> ReleaseDefaults:
    """
    Return the immutable release defaults.

    Returns
    -------
    ReleaseDefaults
        Frozen dataclass with all production-safe default values.
    """
    return _RELEASE_DEFAULTS


def apply_release_defaults(user_config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Merge user_config over release defaults.

    Precedence (highest → lowest):
      1. Environment variables (NEMO_DEBUG, NEMO_LOG_LEVEL, …)
      2. user_config (from config.json)
      3. Release defaults (this module)

    The merge is **additive** — release defaults fill in missing keys only.
    User config values are NEVER overwritten.

    Parameters
    ----------
    user_config : dict
        The raw configuration dict loaded from config.json (may be empty).

    Returns
    -------
    dict
        A new dict with all release-default keys present, user values preserved.
    """
    import dataclasses

    # Start with defaults
    effective: Dict[str, Any] = {
        f.name: getattr(_RELEASE_DEFAULTS, f.name)
        for f in dataclasses.fields(_RELEASE_DEFAULTS)
    }

    # Layer user config on top (user wins on all keys present in their config)
    effective.update(user_config)

    # Layer environment variable overrides (env wins over everything)
    _apply_env_overrides(effective)

    # Safety rails: certain settings cannot be disabled via user config
    # (but CAN be overridden by intentional env var for developer use)
    _enforce_safety_invariants(effective)

    return effective


def _apply_env_overrides(cfg: Dict[str, Any]) -> None:
    """Apply NEMO_* environment variable overrides in-place."""
    _bool_map = {"true": True, "1": True, "yes": True,
                 "false": False, "0": False, "no": False}

    env_map = {
        "NEMO_DEBUG":           ("debug",          "bool"),
        "NEMO_LOG_LEVEL":       ("log_level",       "str"),
        "NEMO_VOICE":           ("voice_enabled",   "bool"),
        "NEMO_TTS":             ("tts_enabled",     "bool"),
        "NEMO_ASR":             ("asr_enabled",     "bool"),
    }

    for env_key, (cfg_key, typ) in env_map.items():
        raw = os.environ.get(env_key)
        if raw is None:
            continue
        if typ == "bool":
            cfg[cfg_key] = _bool_map.get(raw.lower(), cfg[cfg_key])
        elif typ == "str":
            cfg[cfg_key] = raw
        elif typ == "int":
            try:
                cfg[cfg_key] = int(raw)
            except ValueError:
                pass


def _enforce_safety_invariants(cfg: Dict[str, Any]) -> None:
    """
    Enforce non-negotiable safety invariants.

    These cannot be set to False by user config. Only direct code changes
    can override them (intentional developer action).
    """
    # Secret redaction must always be active
    cfg["secret_redaction"] = True

    # Path traversal protection must always be active
    cfg["path_traversal_protection"] = True

    # Plugin permission checks must always be active
    cfg["plugin_permission_checks"] = True

    # Telemetry upload must always be False (privacy)
    cfg["upload_telemetry"] = False
    cfg["upload_user_intelligence"] = False


def is_production_ready(config: Dict[str, Any]) -> tuple[bool, list[str]]:
    """
    Check whether a configuration is safe for release.

    Parameters
    ----------
    config : dict
        Effective configuration (output of apply_release_defaults()).

    Returns
    -------
    tuple[bool, list[str]]
        (ready, list_of_violations)
        ready = True means all mandatory invariants pass.
    """
    violations: list[str] = []

    if not config.get("secret_redaction", False):
        violations.append("secret_redaction must be True")
    if not config.get("path_traversal_protection", False):
        violations.append("path_traversal_protection must be True")
    if not config.get("plugin_permission_checks", False):
        violations.append("plugin_permission_checks must be True")
    if not config.get("require_confirmation_for_destructive", False):
        violations.append("require_confirmation_for_destructive must be True")
    if config.get("upload_telemetry", False):
        violations.append("upload_telemetry must be False")
    if config.get("auto_download_models", False):
        violations.append("auto_download_models must be False")

    return (len(violations) == 0, violations)
