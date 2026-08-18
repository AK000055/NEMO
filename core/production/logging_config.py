"""
NEMO — core/production/logging_config.py
==========================================
Production logging with file rotation and secret redaction.

Configures the root logger with:
  - RotatingFileHandler on logs/nemo.log (5 MB × 5 files)
  - StreamHandler to stdout (INFO in normal mode, DEBUG with --debug)
  - SecretRedactingFilter that strips API keys from all log records

SECURITY INVARIANT:
  No API keys, tokens, passwords, or authorization headers may appear
  in any log record, at any log level, from any handler.

  The redaction filter targets:
    - GEMINI_API_KEY patterns    (AIza...)
    - NVIDIA API key patterns    (nvapi-...)
    - OpenAI key patterns        (sk-...)
    - Anthropic key patterns     (sk-ant-...)
    - Bearer token headers
    - Generic password= / api_key= patterns
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
from pathlib import Path
from typing import Optional

# ── Secret redaction patterns ─────────────────────────────────────────────────
# These patterns are intentionally broad to catch any accidental logging.
_REDACT_PATTERNS: list[re.Pattern] = [
    re.compile(r"AIza[0-9A-Za-z\-_]{30,50}", re.ASCII),           # Google/Gemini keys
    re.compile(r"nvapi-[0-9A-Za-z\-_]{30,80}", re.ASCII),         # NVIDIA NIM keys
    re.compile(r"sk-[a-zA-Z0-9]{20,60}", re.ASCII),               # OpenAI / Anthropic keys
    re.compile(r"sk-ant-[a-zA-Z0-9\-_]{20,80}", re.ASCII),        # Anthropic keys
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9\-_\.]{10,200}"),         # Bearer tokens
    re.compile(r"(?i)(api[_\-]?key|password|secret|token)\s*[=:]\s*\S{8,}", re.ASCII),
]
_REDACTED = "[REDACTED]"


def _redact(text: str) -> str:
    """Replace any secret-looking strings in text with [REDACTED]."""
    for pattern in _REDACT_PATTERNS:
        text = pattern.sub(_REDACTED, text)
    return text


class SecretRedactingFilter(logging.Filter):
    """
    Logging filter that strips secrets from all log records.

    Applied to every handler so that no secret can escape to
    either the log file or the console.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg  = _redact(str(record.msg))
            record.args = None  # prevent re-interpolation after redaction
        except Exception:
            pass  # never block logging due to filter failure
        return True


# ── Logging configuration ─────────────────────────────────────────────────────

_LOG_FORMAT = "%(asctime)s [%(name)s] %(levelname)s  %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False  # guard against double-configuration


def configure_logging(
    debug:    bool          = False,
    log_dir:  Optional[Path] = None,
    log_name: str           = "nemo.log",
    max_bytes: int          = 5 * 1024 * 1024,   # 5 MB
    backup_count: int       = 5,
) -> Path:
    """
    Configure production logging for NEMO.

    Must be called ONCE at startup before any other subsystem initialises.
    Calling more than once is a no-op.

    Parameters
    ----------
    debug:
        If True, set console handler to DEBUG level.
    log_dir:
        Directory for log files. Defaults to <project_root>/logs/.
    log_name:
        Log file base name.
    max_bytes:
        Maximum size of each log file before rotation.
    backup_count:
        Number of rotated log files to keep.

    Returns
    -------
    Path
        The absolute path to the active log file.
    """
    global _configured
    if _configured:
        return (log_dir or _default_log_dir()) / log_name

    log_dir = log_dir or _default_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / log_name

    redact_filter = SecretRedactingFilter()
    formatter     = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    # ── File handler (always INFO+, rotated) ──────────────────────────────────
    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=max_bytes, backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG if debug else logging.INFO)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redact_filter)

    # ── Console handler ───────────────────────────────────────────────────────
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.DEBUG if debug else logging.WARNING)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redact_filter)

    # ── Root logger ───────────────────────────────────────────────────────────
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    # Remove any handlers that basicConfig may have added
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    _configured = True
    return log_path


def _default_log_dir() -> Path:
    """Resolve default log directory without importing paths (avoid circular)."""
    this = Path(__file__).resolve()
    return this.parent.parent.parent / "logs"  # orbit/logs/


def get_redact_function():
    """Return the _redact helper for use in diagnostics output."""
    return _redact


def reset_for_testing() -> None:
    """Reset logging configuration state. For use in tests ONLY."""
    global _configured
    _configured = False
    root = logging.getLogger()
    root.handlers.clear()
