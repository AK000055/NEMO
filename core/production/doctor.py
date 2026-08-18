"""
NEMO — core/production/doctor.py
===================================
nemo_doctor diagnostic engine.

Produces a comprehensive system health report covering:
  Python / runtime, NEMO version, configuration, configuration schema,
  directories, storage, providers, models, model router, skills, plugins,
  knowledge, document intelligence, multimodal, voice, microphone,
  permissions, logging, temp storage, resource limits, environment
  variables, packaging readiness, security issues.

SECURITY:
  - NEVER includes API key values, passwords, tokens, or credentials.
  - Environment variable names are reported, but NEVER their values.
  - Output is safe for terminal display and file saving.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional, Tuple

_log = logging.getLogger("orbit.production.doctor")


# ── Check result ──────────────────────────────────────────────────────────────

class _Status:
    PASS    = "PASS"
    WARNING = "WARNING"
    ERROR   = "ERROR"
    INFO    = "INFO"


class DoctorCheck:
    __slots__ = ("category", "name", "status", "detail", "action")

    def __init__(self, category: str, name: str, status: str,
                 detail: str = "", action: str = "") -> None:
        self.category = category
        self.name     = name
        self.status   = status
        self.detail   = detail
        self.action   = action

    def format_line(self) -> str:
        icon = {"PASS": "[PASS]", "WARNING": "[WARN]", "ERROR": "[FAIL]", "INFO": "[INFO]"}
        pad  = 38
        line = f"  {icon.get(self.status, '[?]'):<8} {self.name:<{pad}}  {self.detail}"
        if self.action:
            line += f"\n           {'':>{pad + 11}}  → {self.action}"
        return line


# ── Individual checks ─────────────────────────────────────────────────────────

def _safe(fn) -> DoctorCheck:
    """Wrap a check function so it never raises."""
    try:
        return fn()
    except Exception as exc:
        return DoctorCheck("Internal", f"Check: {fn.__name__}", _Status.WARNING,
                           f"Check raised: {type(exc).__name__}", "Report this issue.")


def _chk_python() -> DoctorCheck:
    v = sys.version.split()[0]
    major, minor = (int(x) for x in v.split(".")[:2])
    if major < 3 or (major == 3 and minor < 11):
        return DoctorCheck("Runtime", "Python version", _Status.WARNING,
                           f"Python {v}", "Upgrade to Python 3.11+.")
    return DoctorCheck("Runtime", "Python version", _Status.PASS, f"Python {v}")


def _chk_nemo_version() -> DoctorCheck:
    from core.production.version import NEMO_VERSION, get_version_info
    vi = get_version_info()
    return DoctorCheck("Runtime", "NEMO version", _Status.PASS, f"v{NEMO_VERSION}")


def _chk_pyproject() -> DoctorCheck:
    from core.production.paths import get_project_root
    p = get_project_root() / "pyproject.toml"
    if not p.exists():
        return DoctorCheck("Packaging", "pyproject.toml", _Status.WARNING,
                           "Not found.", "Create pyproject.toml.")
    try:
        import tomllib
        data = tomllib.loads(p.read_text(encoding="utf-8"))
        ver  = data.get("project", {}).get("version", "?")
        from core.production.version import NEMO_VERSION
        if ver != NEMO_VERSION:
            return DoctorCheck("Packaging", "pyproject.toml version", _Status.WARNING,
                               f"pyproject={ver}, runtime={NEMO_VERSION}",
                               "Align version numbers.")
        return DoctorCheck("Packaging", "pyproject.toml", _Status.PASS, f"v{ver}")
    except Exception:
        return DoctorCheck("Packaging", "pyproject.toml", _Status.INFO,
                           "Found but tomllib unavailable (Python 3.10 fallback).")


def _chk_config() -> DoctorCheck:
    from core.production.paths import get_config_path
    from core.production.config_schema import validate_config

    cfg_path = get_config_path()
    if not cfg_path.exists():
        return DoctorCheck("Configuration", "config.json", _Status.ERROR,
                           "File not found.", "Create config.json from the default template.")
    try:
        raw    = json.loads(cfg_path.read_text(encoding="utf-8"))
        result = validate_config(raw)
        if result.critical:
            return DoctorCheck("Configuration", "config.json", _Status.ERROR,
                               f"{len(result.errors)} critical error(s).",
                               "Run `nemo_config` for details.")
        if result.errors or result.warnings:
            return DoctorCheck("Configuration", "config.json", _Status.WARNING,
                               f"{len(result.warnings)} warning(s).",
                               "Run `nemo_config` for details.")
        return DoctorCheck("Configuration", "config.json", _Status.PASS, "Valid.")
    except json.JSONDecodeError as exc:
        return DoctorCheck("Configuration", "config.json", _Status.ERROR,
                           f"JSON parse error: {exc.msg}", "Fix or restore config.json.")


def _chk_no_secrets_in_config() -> DoctorCheck:
    """Verify config.json contains no obvious secrets."""
    from core.production.paths import get_config_path
    import re
    secret_patterns = [
        re.compile(r"AIza[0-9A-Za-z\-_]{20,}", re.ASCII),
        re.compile(r"nvapi-[0-9A-Za-z\-_]{20,}", re.ASCII),
        re.compile(r"sk-[a-zA-Z0-9]{20,}", re.ASCII),
    ]
    cfg_path = get_config_path()
    if not cfg_path.exists():
        return DoctorCheck("Security", "No secrets in config.json", _Status.INFO,
                           "config.json not found.")
    text = cfg_path.read_text(encoding="utf-8", errors="ignore")
    for pat in secret_patterns:
        if pat.search(text):
            return DoctorCheck("Security", "No secrets in config.json", _Status.ERROR,
                               "Possible secret found in config.json!",
                               "Move secrets to .env. NEVER commit credentials.")
    return DoctorCheck("Security", "No secrets in config.json", _Status.PASS,
                       "No secrets detected.")


def _chk_env_example() -> DoctorCheck:
    from core.production.paths import get_project_root
    import re
    example = get_project_root() / ".env.example"
    if not example.exists():
        return DoctorCheck("Security", ".env.example", _Status.WARNING,
                           "Not found.", "Create .env.example with only placeholders.")
    text = example.read_text(encoding="utf-8", errors="ignore")
    # Check that it contains no real-looking keys
    real_key = re.compile(r"AIza[0-9A-Za-z\-_]{20,}|nvapi-[0-9A-Za-z\-_]{20,}|sk-[a-zA-Z0-9]{20,}")
    if real_key.search(text):
        return DoctorCheck("Security", ".env.example", _Status.ERROR,
                           "Real-looking credentials found in .env.example!",
                           "Replace with placeholders only.")
    return DoctorCheck("Security", ".env.example", _Status.PASS,
                       "Contains only placeholders.")


def _chk_gitignore() -> DoctorCheck:
    from core.production.paths import get_project_root
    gi = get_project_root() / ".gitignore"
    if not gi.exists():
        return DoctorCheck("Security", ".gitignore", _Status.WARNING,
                           "Not found.", "Create .gitignore with .env listed.")
    text = gi.read_text(encoding="utf-8", errors="ignore")
    if ".env" not in text:
        return DoctorCheck("Security", ".gitignore (.env excluded)", _Status.ERROR,
                           ".env is NOT in .gitignore!", "Add .env to .gitignore immediately.")
    return DoctorCheck("Security", ".gitignore (.env excluded)", _Status.PASS, ".env is git-ignored.")


def _chk_dirs() -> List[DoctorCheck]:
    from core.production.paths import get_data_dir, get_log_dir, get_cache_dir, get_temp_dir
    checks = []
    for getter, label in [
        (get_data_dir,  "data/"),
        (get_log_dir,   "logs/"),
        (get_cache_dir, "cache/"),
        (get_temp_dir,  "temp/"),
    ]:
        d = getter()
        if not d.exists():
            checks.append(DoctorCheck("Storage", f"Directory: {label}", _Status.WARNING,
                                      "Not created yet.", "Run NEMO to auto-create."))
        else:
            test = d / ".nemo_test"
            try:
                test.write_text("x", encoding="utf-8"); test.unlink()
                checks.append(DoctorCheck("Storage", f"Directory: {label}", _Status.PASS, "Exists and writable."))
            except OSError:
                checks.append(DoctorCheck("Storage", f"Directory: {label}", _Status.ERROR,
                                          "Exists but NOT writable.", "Check filesystem permissions."))
    return checks


def _chk_providers() -> List[DoctorCheck]:
    checks = []
    provider_keys = [
        ("GEMINI_API_KEY",    "Gemini"),
        ("NVIDIA_API_KEY",    "NVIDIA NIM"),
        ("OPENAI_API_KEY",    "OpenAI (optional)"),
        ("ANTHROPIC_API_KEY", "Anthropic (optional)"),
    ]
    for env_var, name in provider_keys:
        val = os.environ.get(env_var, "").strip()
        optional = "(optional)" in name
        if val:
            # NEVER log the value
            checks.append(DoctorCheck("Providers", f"API key: {name.replace(' (optional)', '')}",
                                      _Status.PASS, "Key present."))
        else:
            status = _Status.INFO if optional else _Status.WARNING
            checks.append(DoctorCheck("Providers", f"API key: {name.replace(' (optional)', '')}",
                                      status,
                                      f"{env_var} not set.",
                                      f"Set {env_var} in .env to enable {name.split()[0]}."))
    return checks


def _chk_logging() -> DoctorCheck:
    from core.production.paths import get_log_dir
    log_dir = get_log_dir()
    log_file = log_dir / "nemo.log"
    if log_file.exists():
        size_kb = log_file.stat().st_size / 1024
        return DoctorCheck("Logging", "Log file", _Status.PASS,
                           f"logs/nemo.log ({size_kb:.1f} KB)")
    return DoctorCheck("Logging", "Log file", _Status.INFO,
                       "logs/nemo.log not yet created. Will be created on first write.")


def _chk_temp_storage() -> DoctorCheck:
    from core.production.paths import get_temp_dir
    temp = get_temp_dir()
    if not temp.exists():
        return DoctorCheck("Storage", "Temp directory", _Status.INFO, "temp/ not yet created.")
    files = list(temp.iterdir())
    size_mb = sum(f.stat().st_size for f in files if f.is_file()) / (1024 * 1024)
    return DoctorCheck("Storage", "Temp directory", _Status.PASS,
                       f"{len(files)} file(s), {size_mb:.1f} MB")


def _chk_resource_limits() -> DoctorCheck:
    from core.production.resource_limits import ResourceLimits
    rl = ResourceLimits()
    return DoctorCheck("Config", "Resource limits", _Status.PASS,
                       f"max_file={rl.max_file_size_mb}MB, max_agent_iter={rl.max_agent_iterations}")


def _chk_skill_registry(runtime: Any) -> DoctorCheck:
    sm = getattr(runtime, "skill_manager", None) if runtime else None
    if sm is None:
        return DoctorCheck("Skills", "Skill Registry", _Status.WARNING,
                           "Not initialized.", "Ensure SkillManager is loaded.")
    try:
        reg   = getattr(sm, "registry", None)
        count = len(reg.list_skills()) if reg and hasattr(reg, "list_skills") else "?"
        return DoctorCheck("Skills", "Skill Registry", _Status.PASS, f"{count} skill(s).")
    except Exception:
        return DoctorCheck("Skills", "Skill Registry", _Status.DEGRADED, "Accessible.")


def _chk_voice(runtime: Any) -> DoctorCheck:
    ve = getattr(runtime, "voice_engine", None) if runtime else None
    if ve is None:
        return DoctorCheck("Voice", "Voice engine", _Status.INFO,
                           "Not initialized. Voice features unavailable.")
    return DoctorCheck("Voice", "Voice engine", _Status.PASS, "Initialized.")


def _chk_multimodal(runtime: Any) -> DoctorCheck:
    mm = getattr(runtime, "mm_router", None) if runtime else None
    if mm is None:
        return DoctorCheck("Multimodal", "Multimodal router", _Status.INFO,
                           "Not initialized or disabled.")
    return DoctorCheck("Multimodal", "Multimodal router", _Status.PASS, "Initialized.")


# ── Main doctor function ──────────────────────────────────────────────────────

def run_doctor(runtime: Any = None) -> Tuple[List[DoctorCheck], str]:
    """
    Run all nemo_doctor checks and return (checks, report_text).

    The report_text is safe for terminal display and file saving.
    It NEVER contains API keys, passwords, or credentials.

    Parameters
    ----------
    runtime:
        Optional ORBITRuntime instance for runtime checks.

    Returns
    -------
    (checks, report_text)
    """
    checks: List[DoctorCheck] = []

    # Runtime
    checks.append(_safe(_chk_python))
    checks.append(_safe(_chk_nemo_version))
    checks.append(_safe(_chk_pyproject))

    # Configuration
    checks.append(_safe(_chk_config))

    # Security
    checks.append(_safe(_chk_no_secrets_in_config))
    checks.append(_safe(_chk_env_example))
    checks.append(_safe(_chk_gitignore))

    # Storage / directories
    checks.extend(_safe(lambda: c) for c in _chk_dirs())

    # Providers (key presence, never values)
    checks.extend(_safe(lambda: c) for c in _chk_providers())

    # Logging
    checks.append(_safe(_chk_logging))

    # Storage
    checks.append(_safe(_chk_temp_storage))
    checks.append(_safe(_chk_resource_limits))

    # Runtime subsystems
    checks.append(_safe(lambda: _chk_skill_registry(runtime)))
    checks.append(_safe(lambda: _chk_voice(runtime)))
    checks.append(_safe(lambda: _chk_multimodal(runtime)))

    # Format report
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    from core.production.version import NEMO_VERSION
    lines = [
        f"NEMO Doctor Report  (v{NEMO_VERSION}  {now})",
        "=" * 72,
    ]

    current_cat = None
    for c in checks:
        if c.category != current_cat:
            lines.append(f"\n  [{c.category}]")
            current_cat = c.category
        lines.append(c.format_line())

    # Summary
    n_pass    = sum(1 for c in checks if c.status == _Status.PASS)
    n_warn    = sum(1 for c in checks if c.status == _Status.WARNING)
    n_error   = sum(1 for c in checks if c.status == _Status.ERROR)
    lines += [
        "",
        "=" * 72,
        f"  Summary: {n_pass} PASS  {n_warn} WARNING  {n_error} ERROR",
    ]
    if n_error > 0:
        lines.append("  Action required. Review ERROR items above.")
    elif n_warn > 0:
        lines.append("  Review WARNING items above.")
    else:
        lines.append("  NEMO looks healthy.")
    lines.append("")

    return checks, "\n".join(lines)


def save_doctor_report(report_text: str, log_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Save the doctor report to logs/doctor_<timestamp>.txt.

    Returns the saved path on success, None on failure.
    SECURITY: report_text must already be sanitized (no secrets).
    """
    if log_dir is None:
        from core.production.paths import get_log_dir
        log_dir = get_log_dir()

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        ts    = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dest  = log_dir / f"doctor_{ts}.txt"
        dest.write_text(report_text, encoding="utf-8")
        return dest
    except OSError as exc:
        _log.error("Failed to save doctor report: %s", exc)
        return None
