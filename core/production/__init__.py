"""
NEMO — core/production/__init__.py
===================================
Production subsystem public API.

This package provides production hardening for the NEMO assistant:
  version           — single authoritative version
  paths             — Windows-first path management
  errors            — unified error taxonomy
  health            — subsystem health model
  config_schema     — typed configuration validation
  startup_diagnostics — startup health checker
  logging_config    — production logging with redaction
  permissions       — capability permission metadata
  plugin_lifecycle  — formal plugin lifecycle state machine
  resource_limits   — configurable resource limits
  cleanup           — temporary data lifecycle
  backup            — atomic backup and recovery
  first_run         — first-run detection and initialization
  metrics           — production performance monitoring

Design constraints:
  - Never redesign existing subsystems
  - All new code is additive only
  - No secrets are ever stored, logged, or emitted
"""

from core.production.version import (
    NEMO_VERSION,
    CONFIG_SCHEMA_VERSION,
    DATA_SCHEMA_VERSION,
    VersionInfo,
    get_version_info,
)
from core.production.paths import (
    get_data_dir,
    get_log_dir,
    get_cache_dir,
    get_temp_dir,
    get_config_path,
    get_backup_dir,
    ensure_directories,
)
from core.production.errors import (
    NEMOErrorCategory,
    NEMOError,
)
from core.production.health import (
    HealthStatus,
    SubsystemHealth,
    SystemHealth,
)
from core.production.resource_limits import (
    ResourceLimits,
    load_resource_limits,
)

__all__ = [
    # Version
    "NEMO_VERSION",
    "CONFIG_SCHEMA_VERSION",
    "DATA_SCHEMA_VERSION",
    "VersionInfo",
    "get_version_info",
    # Paths
    "get_data_dir",
    "get_log_dir",
    "get_cache_dir",
    "get_temp_dir",
    "get_config_path",
    "get_backup_dir",
    "ensure_directories",
    # Errors
    "NEMOErrorCategory",
    "NEMOError",
    # Health
    "HealthStatus",
    "SubsystemHealth",
    "SystemHealth",
    # Resource limits
    "ResourceLimits",
    "load_resource_limits",
]
