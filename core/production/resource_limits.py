"""
NEMO — core/production/resource_limits.py
===========================================
Configurable resource limits with conservative defaults.

All limits are read from the config dict at startup (under a
"resource_limits" key) and fall back to safe defaults.

Limits fail safely — exceeding a limit raises NEMOResourceError,
never silently corrupts data or blocks indefinitely.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional


@dataclass
class ResourceLimits:
    """
    All configurable resource limits for NEMO.
    Attributes are intentionally conservative.
    """
    # Request / content limits
    max_request_length:      int = 32_768    # characters
    max_file_size_mb:        int = 50        # MB
    max_media_size_mb:       int = 100       # MB
    max_document_size_mb:    int = 50        # MB

    # Concurrency / iteration limits
    max_concurrent_ops:      int = 4
    max_planner_steps:       int = 50
    max_agent_iterations:    int = 20
    max_retries:             int = 3

    # Plugin limits
    max_plugins:             int = 50

    # Storage limits
    max_temp_storage_mb:     int = 500       # MB total in temp/
    temp_file_max_age_hours: int = 24

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_request_length":      self.max_request_length,
            "max_file_size_mb":        self.max_file_size_mb,
            "max_media_size_mb":       self.max_media_size_mb,
            "max_document_size_mb":    self.max_document_size_mb,
            "max_concurrent_ops":      self.max_concurrent_ops,
            "max_planner_steps":       self.max_planner_steps,
            "max_agent_iterations":    self.max_agent_iterations,
            "max_retries":             self.max_retries,
            "max_plugins":             self.max_plugins,
            "max_temp_storage_mb":     self.max_temp_storage_mb,
            "temp_file_max_age_hours": self.temp_file_max_age_hours,
        }


def _clamp_int(raw: dict, key: str, default: int, lo: int, hi: int) -> int:
    val = raw.get(key)
    if val is None:
        return default
    try:
        v = int(val)
        return max(lo, min(hi, v))
    except (TypeError, ValueError):
        return default


def load_resource_limits(config: Dict[str, Any]) -> ResourceLimits:
    """
    Load resource limits from the config dict.

    The config dict may include a 'resource_limits' sub-section.
    Missing or invalid values fall back to conservative defaults.

    Parameters
    ----------
    config:
        The full parsed config.json dict (or coerced equivalent).

    Returns
    -------
    ResourceLimits with all fields populated.
    """
    raw = config.get("resource_limits", {}) if isinstance(config, dict) else {}
    if not isinstance(raw, dict):
        raw = {}

    return ResourceLimits(
        max_request_length      = _clamp_int(raw, "max_request_length",      32_768, 256,   10_000_000),
        max_file_size_mb        = _clamp_int(raw, "max_file_size_mb",        50,     1,     10_000),
        max_media_size_mb       = _clamp_int(raw, "max_media_size_mb",       100,    1,     10_000),
        max_document_size_mb    = _clamp_int(raw, "max_document_size_mb",    50,     1,     10_000),
        max_concurrent_ops      = _clamp_int(raw, "max_concurrent_ops",      4,      1,     64),
        max_planner_steps       = _clamp_int(raw, "max_planner_steps",       50,     1,     1000),
        max_agent_iterations    = _clamp_int(raw, "max_agent_iterations",    20,     1,     500),
        max_retries             = _clamp_int(raw, "max_retries",             3,      0,     20),
        max_plugins             = _clamp_int(raw, "max_plugins",             50,     1,     500),
        max_temp_storage_mb     = _clamp_int(raw, "max_temp_storage_mb",     500,    10,    100_000),
        temp_file_max_age_hours = _clamp_int(raw, "temp_file_max_age_hours", 24,     1,     168),
    )


def check_file_size(path: Path, limits: ResourceLimits, kind: str = "file") -> None:
    """
    Raise NEMOResourceError if the file exceeds the size limit for `kind`.

    Parameters
    ----------
    path : Path to the file to check.
    limits : ResourceLimits instance.
    kind : 'file', 'media', or 'document'.
    """
    from core.production.errors import NEMOResourceError

    limit_map = {
        "file":     limits.max_file_size_mb,
        "media":    limits.max_media_size_mb,
        "document": limits.max_document_size_mb,
    }
    max_mb = limit_map.get(kind, limits.max_file_size_mb)
    try:
        size_mb = path.stat().st_size / (1024 * 1024)
    except OSError:
        return  # file doesn't exist yet or can't be checked

    if size_mb > max_mb:
        raise NEMOResourceError(
            f"{kind.capitalize()} size {size_mb:.1f} MB exceeds limit {max_mb} MB: {path.name}",
            user_message=(
                f"The {kind} '{path.name}' ({size_mb:.1f} MB) exceeds the "
                f"maximum allowed size of {max_mb} MB."
            ),
            technical_detail=f"File: {path.name}, size: {size_mb:.2f} MB, limit: {max_mb} MB",
        )


def check_request_length(text: str, limits: ResourceLimits) -> None:
    """
    Raise NEMOResourceError if the request text is too long.
    """
    from core.production.errors import NEMOResourceError

    if len(text) > limits.max_request_length:
        raise NEMOResourceError(
            f"Request length {len(text)} exceeds limit {limits.max_request_length} characters.",
            user_message=(
                f"Your request is too long ({len(text):,} characters). "
                f"Maximum is {limits.max_request_length:,} characters."
            ),
        )
