"""
NEMO — core/production/config_schema.py
=========================================
Typed configuration validation for config.json.

Validates the full NEMO configuration structure and provides safe
defaults for all optional keys. Invalid optional config produces a
warning + default. Invalid critical config produces an error.

SECURITY: Never validates or stores secrets. API keys live in .env only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ── Validation result ──────────────────────────────────────────────────────────

@dataclass
class ConfigValidationResult:
    """
    Result of validating config.json.

    Attributes
    ----------
    ok : bool
        True if the configuration is usable (errors may still exist for
        non-critical keys, but safe defaults have been applied).
    critical : bool
        True if a critical configuration error exists that prevents startup.
    errors : list of str
        Error messages for invalid values. Displayed to user.
    warnings : list of str
        Warning messages for invalid optional values where defaults apply.
    applied_defaults : list of str
        Keys where default values were substituted.
    coerced : dict
        The validated + coerced configuration dict with defaults applied.
    """
    ok:               bool
    critical:         bool
    errors:           List[str]
    warnings:         List[str]
    applied_defaults: List[str]
    coerced:          Dict[str, Any]

    def format_report(self) -> str:
        """Return a human-readable validation report."""
        lines = ["Configuration Validation"]
        if self.errors:
            lines.append("  ERRORS:")
            for e in self.errors:
                lines.append(f"    [ERROR] {e}")
        if self.warnings:
            lines.append("  WARNINGS:")
            for w in self.warnings:
                lines.append(f"    [WARN]  {w}")
        if self.applied_defaults:
            lines.append("  Defaults applied:")
            for d in self.applied_defaults:
                lines.append(f"    [DEFAULT] {d}")
        if not self.errors and not self.warnings:
            lines.append("  OK — configuration is valid.")
        return "\n".join(lines)


# ── Internal helpers ───────────────────────────────────────────────────────────

def _require_str(raw: dict, key: str, default: str, errors: list, warnings: list,
                 applied: list, *, allow_empty: bool = False) -> str:
    val = raw.get(key)
    if val is None:
        applied.append(f"{key} = {default!r}")
        return default
    if not isinstance(val, str) or (not allow_empty and not val.strip()):
        errors.append(f"'{key}' must be a non-empty string, got {val!r}.")
        applied.append(f"{key} = {default!r} (fallback)")
        return default
    return val


def _require_float(raw: dict, key: str, default: float, lo: float, hi: float,
                   errors: list, warnings: list, applied: list) -> float:
    val = raw.get(key)
    if val is None:
        applied.append(f"{key} = {default}")
        return default
    try:
        fval = float(val)
    except (TypeError, ValueError):
        warnings.append(f"'{key}' must be a number, got {val!r}. Using default {default}.")
        applied.append(f"{key} = {default}")
        return default
    if not (lo <= fval <= hi):
        warnings.append(f"'{key}' = {fval} is outside [{lo}, {hi}]. Using default {default}.")
        applied.append(f"{key} = {default}")
        return default
    return fval


def _require_int(raw: dict, key: str, default: int, lo: int, hi: int,
                 errors: list, warnings: list, applied: list) -> int:
    val = raw.get(key)
    if val is None:
        applied.append(f"{key} = {default}")
        return default
    try:
        ival = int(val)
    except (TypeError, ValueError):
        warnings.append(f"'{key}' must be an integer, got {val!r}. Using default {default}.")
        applied.append(f"{key} = {default}")
        return default
    if not (lo <= ival <= hi):
        warnings.append(f"'{key}' = {ival} is outside [{lo}, {hi}]. Using default {default}.")
        applied.append(f"{key} = {default}")
        return default
    return ival


def _require_bool(raw: dict, key: str, default: bool, warnings: list, applied: list) -> bool:
    val = raw.get(key)
    if val is None:
        applied.append(f"{key} = {default}")
        return default
    if not isinstance(val, bool):
        warnings.append(f"'{key}' must be a boolean, got {val!r}. Using default {default}.")
        applied.append(f"{key} = {default}")
        return default
    return val


# ── Section validators ─────────────────────────────────────────────────────────

def _validate_nvidia(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    return {
        "enabled":         _require_bool(cfg, "enabled",         True,  warnings, applied),
        "base_url":        _require_str (cfg, "base_url",        "https://integrate.api.nvidia.com/v1",
                                         errors, warnings, applied),
        "default_model":   _require_str (cfg, "default_model",   "meta/llama-3.1-70b-instruct",
                                         errors, warnings, applied),
        "timeout_seconds": _require_int (cfg, "timeout_seconds", 30, 1, 300,
                                         errors, warnings, applied),
        "max_retries":     _require_int (cfg, "max_retries",     2, 0, 10,
                                         errors, warnings, applied),
    }


def _validate_model_routing(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    mode = _require_str(cfg, "mode", "manual", errors, warnings, applied)
    if mode not in ("manual", "auto"):
        warnings.append(f"model_routing.mode '{mode}' is unknown. Using 'manual'.")
        mode = "manual"
        applied.append("model_routing.mode = 'manual'")

    raw_weights = cfg.get("weights", {})
    if not isinstance(raw_weights, dict):
        warnings.append("model_routing.weights must be a dict. Using defaults.")
        raw_weights = {}
        applied.append("model_routing.weights = defaults")

    default_weights = {
        "capability": 100.0, "provider_health": 30.0, "priority": 20.0,
        "preference": 25.0, "reliability": 20.0, "latency": 10.0, "cost": 5.0,
    }
    weights = {}
    for wk, wv_default in default_weights.items():
        weights[wk] = _require_float(raw_weights, wk, wv_default, 0.0, 1000.0,
                                     errors, warnings, applied)
    return {
        "mode":                 mode,
        "max_fallback_attempts": _require_int(cfg, "max_fallback_attempts", 2, 0, 10,
                                              errors, warnings, applied),
        "allow_experimental":   _require_bool(cfg, "allow_experimental", False, warnings, applied),
        "weights":              weights,
    }


def _validate_cognitive(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    profile = _require_str(cfg, "default_profile", "balanced", errors, warnings, applied)
    valid_profiles = {"balanced", "precise", "creative", "fast"}
    if profile not in valid_profiles:
        warnings.append(f"cognitive.default_profile '{profile}' is unknown. Using 'balanced'.")
        profile = "balanced"
        applied.append("cognitive.default_profile = 'balanced'")
    return {
        "enabled":                  _require_bool (cfg, "enabled",                  True,   warnings, applied),
        "clarification_threshold":  _require_float(cfg, "clarification_threshold",  0.35,   0.0, 1.0,
                                                   errors, warnings, applied),
        "default_profile":          profile,
    }


def _validate_knowledge(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    return {
        "enabled":           _require_bool (cfg, "enabled",           True,  warnings, applied),
        "quality_threshold": _require_float(cfg, "quality_threshold", 0.3, 0.0, 1.0,
                                            errors, warnings, applied),
        "minimum_confidence":_require_float(cfg, "minimum_confidence",0.2, 0.0, 1.0,
                                            errors, warnings, applied),
        "maximum_claims":    _require_int  (cfg, "maximum_claims",    10,  1, 1000,
                                            errors, warnings, applied),
        "graph_enabled":     _require_bool (cfg, "graph_enabled",     True,  warnings, applied),
    }


def _validate_reflection(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    return {
        "enabled":            _require_bool (cfg, "enabled",            True,  warnings, applied),
        "minimum_quality":    _require_float(cfg, "minimum_quality",    0.5, 0.0, 1.0,
                                             errors, warnings, applied),
        "minimum_confidence": _require_float(cfg, "minimum_confidence", 0.3, 0.0, 1.0,
                                             errors, warnings, applied),
        "require_citations":  _require_bool (cfg, "require_citations",  False, warnings, applied),
        "strict_mode":        _require_bool (cfg, "strict_mode",        False, warnings, applied),
    }


def _validate_user_intelligence(raw: dict, errors: list, warnings: list, applied: list) -> dict:
    cfg = raw if isinstance(raw, dict) else {}
    return {
        "enabled":                           _require_bool (cfg, "enabled",                           True,  warnings, applied),
        "learning_enabled":                  _require_bool (cfg, "learning_enabled",                  True,  warnings, applied),
        "profile_enabled":                   _require_bool (cfg, "profile_enabled",                   True,  warnings, applied),
        "habits_enabled":                    _require_bool (cfg, "habits_enabled",                    True,  warnings, applied),
        "preferences_enabled":               _require_bool (cfg, "preferences_enabled",               True,  warnings, applied),
        "workflows_enabled":                 _require_bool (cfg, "workflows_enabled",                 True,  warnings, applied),
        "model_preference_learning_enabled": _require_bool (cfg, "model_preference_learning_enabled", True,  warnings, applied),
        "recommendations_enabled":           _require_bool (cfg, "recommendations_enabled",           True,  warnings, applied),
        "storage_path":                      _require_str  (cfg, "storage_path",                      "data/user_intelligence",
                                                            errors, warnings, applied),
        "max_history_entries":               _require_int  (cfg, "max_history_entries",               1000, 10, 100_000,
                                                            errors, warnings, applied),
        "max_workflow_history":              _require_int  (cfg, "max_workflow_history",              200,  10, 10_000,
                                                            errors, warnings, applied),
        "prediction_threshold":              _require_float(cfg, "prediction_threshold",              0.40, 0.0, 1.0,
                                                            errors, warnings, applied),
        "recommendation_limit":              _require_int  (cfg, "recommendation_limit",              3,    1,  50,
                                                            errors, warnings, applied),
    }


# ── Top-level validator ────────────────────────────────────────────────────────

def validate_config(raw: Any) -> ConfigValidationResult:
    """
    Validate and coerce the raw config.json dict.

    Parameters
    ----------
    raw:
        The parsed JSON dict from config.json. Must be a dict.

    Returns
    -------
    ConfigValidationResult
        Always returns a result even if validation fails.
        result.coerced contains the best usable configuration.
        NEVER raises an exception.
    """
    errors: List[str] = []
    warnings: List[str] = []
    applied: List[str] = []

    if not isinstance(raw, dict):
        return ConfigValidationResult(
            ok=False, critical=True,
            errors=["config.json root must be a JSON object (dict)."],
            warnings=[], applied_defaults=[],
            coerced={},
        )

    coerced: Dict[str, Any] = {}

    # Top-level simple values
    coerced["default_llm"]   = _require_str(raw, "default_llm",   "gemini", errors, warnings, applied)
    coerced["gemini_model"]  = _require_str(raw, "gemini_model",  "gemini-2.0-flash-lite", errors, warnings, applied)
    coerced["ollama_model"]  = _require_str(raw, "ollama_model",  "llama3.2", errors, warnings, applied)
    coerced["ollama_host"]   = _require_str(raw, "ollama_host",   "http://localhost:11434", errors, warnings, applied)

    # Sub-sections (all optional — missing → safe defaults)
    coerced["nvidia"]             = _validate_nvidia          (raw.get("nvidia",             {}), errors, warnings, applied)
    coerced["model_routing"]      = _validate_model_routing   (raw.get("model_routing",      {}), errors, warnings, applied)
    coerced["cognitive"]          = _validate_cognitive        (raw.get("cognitive",          {}), errors, warnings, applied)
    coerced["knowledge_core"]     = _validate_knowledge        (raw.get("knowledge_core",     {}), errors, warnings, applied)
    coerced["reflection"]         = _validate_reflection       (raw.get("reflection",         {}), errors, warnings, applied)
    coerced["user_intelligence"]  = _validate_user_intelligence(raw.get("user_intelligence",  {}), errors, warnings, applied)

    # Pass through unknown keys unchanged (forward-compat)
    known_keys = {"default_llm", "gemini_model", "ollama_model", "ollama_host",
                  "nvidia", "model_routing", "cognitive", "knowledge_core",
                  "reflection", "user_intelligence"}
    for k, v in raw.items():
        if k not in known_keys:
            coerced[k] = v

    # Critical errors: only if coerced is completely unusable
    critical = bool(errors and not coerced.get("default_llm"))
    ok = not critical  # warnings don't block operation

    return ConfigValidationResult(
        ok=ok,
        critical=critical,
        errors=errors,
        warnings=warnings,
        applied_defaults=applied,
        coerced=coerced,
    )
