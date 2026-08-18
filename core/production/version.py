"""
NEMO — core/production/version.py
====================================
Single authoritative NEMO version source.

All components that need version information import from here.
NEVER define NEMO_VERSION anywhere else.

Schema versions are separate from the application version and allow
future migrations without a full application version bump.
"""
from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from typing import Optional

# ── Authoritative version constants ──────────────────────────────────────────
# Changing these values is the ONE place to bump NEMO version.
NEMO_VERSION: str = "1.7.0"

# Incremented when config.json schema changes in an incompatible way.
CONFIG_SCHEMA_VERSION: str = "1"

# Incremented when data/ schema changes in an incompatible way.
DATA_SCHEMA_VERSION: str = "1"


@dataclass(frozen=True)
class VersionInfo:
    """
    Complete version information for NEMO.

    All fields are read-only after construction.
    No secrets or credentials are ever included here.
    """
    product_name:          str
    version:               str
    config_schema_version: str
    data_schema_version:   str
    python_version:        str
    platform_name:         str
    platform_release:      str
    architecture:          str
    build_id:              Optional[str]

    def to_dict(self) -> dict:
        """Serialise to a plain dict for CLI output and diagnostics."""
        return {
            "product_name":          self.product_name,
            "version":               self.version,
            "config_schema_version": self.config_schema_version,
            "data_schema_version":   self.data_schema_version,
            "python_version":        self.python_version,
            "platform":              self.platform_name,
            "platform_release":      self.platform_release,
            "architecture":          self.architecture,
            "build_id":              self.build_id or "dev",
        }

    def format_table(self) -> str:
        """Return a human-readable terminal table."""
        lines = [
            "NEMO Version Information",
            "=" * 40,
            f"  Product:         {self.product_name}",
            f"  Version:         {self.version}",
            f"  Config schema:   {self.config_schema_version}",
            f"  Data schema:     {self.data_schema_version}",
            f"  Python:          {self.python_version}",
            f"  Platform:        {self.platform_name} {self.platform_release}",
            f"  Architecture:    {self.architecture}",
            f"  Build:           {self.build_id or 'dev'}",
        ]
        return "\n".join(lines)


def get_version_info(build_id: Optional[str] = None) -> VersionInfo:
    """
    Build a VersionInfo from the current runtime environment.

    Parameters
    ----------
    build_id:
        Optional CI build identifier. None in development mode.

    Returns
    -------
    VersionInfo
        Fully populated version information. Never raises.
    """
    arch_bits, _ = platform.architecture()
    return VersionInfo(
        product_name          = "NEMO",
        version               = NEMO_VERSION,
        config_schema_version = CONFIG_SCHEMA_VERSION,
        data_schema_version   = DATA_SCHEMA_VERSION,
        python_version        = sys.version.split()[0],
        platform_name         = platform.system(),
        platform_release      = platform.release(),
        architecture          = arch_bits,
        build_id              = build_id,
    )
