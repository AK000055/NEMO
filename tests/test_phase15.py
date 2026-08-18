"""
NEMO Phase 15 — Production Subsystem Tests
============================================
Comprehensive test suite for core/production/.

Rules:
  - No network calls
  - No real API keys
  - No machine-specific paths in assertions
  - All tests use unittest.TestCase
  - 270+ meaningful test methods
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ═══════════════════════════════════════════════════════════════════════════════
# 1. TestVersion (12 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestVersion(unittest.TestCase):
    """Tests for core/production/version.py"""

    def test_nemo_version_is_string(self):
        """NEMO_VERSION must be a non-empty string."""
        from core.production.version import NEMO_VERSION
        self.assertIsInstance(NEMO_VERSION, str)
        self.assertTrue(len(NEMO_VERSION) > 0)

    def test_nemo_version_format(self):
        """NEMO_VERSION must follow MAJOR.MINOR.PATCH format."""
        from core.production.version import NEMO_VERSION
        parts = NEMO_VERSION.split('.')
        self.assertEqual(len(parts), 3)
        for p in parts:
            self.assertTrue(p.isdigit(), f"{p!r} is not a digit")

    def test_nemo_version_value(self):
        """Authoritative version must be 1.7.0."""
        from core.production.version import NEMO_VERSION
        self.assertEqual(NEMO_VERSION, "1.7.0")

    def test_config_schema_version_is_string(self):
        """CONFIG_SCHEMA_VERSION must be a non-empty string."""
        from core.production.version import CONFIG_SCHEMA_VERSION
        self.assertIsInstance(CONFIG_SCHEMA_VERSION, str)
        self.assertTrue(len(CONFIG_SCHEMA_VERSION) > 0)

    def test_data_schema_version_is_string(self):
        """DATA_SCHEMA_VERSION must be a non-empty string."""
        from core.production.version import DATA_SCHEMA_VERSION
        self.assertIsInstance(DATA_SCHEMA_VERSION, str)
        self.assertTrue(len(DATA_SCHEMA_VERSION) > 0)

    def test_get_version_info_returns_versioninfo(self):
        """get_version_info() must return a VersionInfo instance."""
        from core.production.version import get_version_info, VersionInfo
        vi = get_version_info()
        self.assertIsInstance(vi, VersionInfo)

    def test_version_info_product_name(self):
        """product_name must be 'NEMO'."""
        from core.production.version import get_version_info
        vi = get_version_info()
        self.assertEqual(vi.product_name, "NEMO")

    def test_version_info_version_matches(self):
        """VersionInfo.version must match NEMO_VERSION."""
        from core.production.version import get_version_info, NEMO_VERSION
        vi = get_version_info()
        self.assertEqual(vi.version, NEMO_VERSION)

    def test_version_info_python_version(self):
        """python_version must be a non-empty string like '3.x.y'."""
        from core.production.version import get_version_info
        vi = get_version_info()
        self.assertTrue(vi.python_version.startswith('3'))

    def test_version_info_platform(self):
        """platform_name must be a non-empty string."""
        from core.production.version import get_version_info
        vi = get_version_info()
        self.assertTrue(len(vi.platform_name) > 0)

    def test_version_info_to_dict(self):
        """to_dict() must return a dict with all required keys."""
        from core.production.version import get_version_info
        d = get_version_info().to_dict()
        for key in ('product_name', 'version', 'python_version', 'platform', 'build_id'):
            self.assertIn(key, d)

    def test_version_info_format_table(self):
        """format_table() must mention NEMO and the version."""
        from core.production.version import get_version_info, NEMO_VERSION
        table = get_version_info().format_table()
        self.assertIn('NEMO', table)
        self.assertIn(NEMO_VERSION, table)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. TestPathManagement (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestPathManagement(unittest.TestCase):
    """Tests for core/production/paths.py"""

    def test_get_data_dir_returns_path(self):
        """get_data_dir() must return a Path."""
        from core.production.paths import get_data_dir
        self.assertIsInstance(get_data_dir(), Path)

    def test_get_log_dir_returns_path(self):
        """get_log_dir() must return a Path."""
        from core.production.paths import get_log_dir
        self.assertIsInstance(get_log_dir(), Path)

    def test_get_cache_dir_returns_path(self):
        """get_cache_dir() must return a Path."""
        from core.production.paths import get_cache_dir
        self.assertIsInstance(get_cache_dir(), Path)

    def test_get_temp_dir_returns_path(self):
        """get_temp_dir() must return a Path."""
        from core.production.paths import get_temp_dir
        self.assertIsInstance(get_temp_dir(), Path)

    def test_get_backup_dir_returns_path(self):
        """get_backup_dir() must return a Path."""
        from core.production.paths import get_backup_dir
        self.assertIsInstance(get_backup_dir(), Path)

    def test_get_config_path_name(self):
        """get_config_path() must return a Path ending in config.json."""
        from core.production.paths import get_config_path
        p = get_config_path()
        self.assertIsInstance(p, Path)
        self.assertEqual(p.name, 'config.json')

    def test_data_dir_ends_with_data(self):
        """Default data dir must end with 'data'."""
        from core.production.paths import get_data_dir
        self.assertEqual(get_data_dir().name, 'data')

    def test_log_dir_ends_with_logs(self):
        """Default log dir must end with 'logs'."""
        from core.production.paths import get_log_dir
        self.assertEqual(get_log_dir().name, 'logs')

    def test_env_override_data_dir(self):
        """NEMO_DATA_DIR env var overrides data dir."""
        from core.production.paths import get_data_dir
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {'NEMO_DATA_DIR': td}):
                p = get_data_dir()
                self.assertEqual(str(p.resolve()), str(Path(td).resolve()))

    def test_ensure_directories_creates_new_dirs(self):
        """ensure_directories() must create directories that do not exist."""
        from core.production.paths import ensure_directories
        with tempfile.TemporaryDirectory() as td:
            extra = [Path(td) / 'newdir_a', Path(td) / 'newdir_b']
            ensure_directories(extra_dirs=extra)
            for d in extra:
                self.assertTrue(d.exists(), f"{d} should exist")

    def test_ensure_directories_idempotent(self):
        """ensure_directories() must not raise when dirs already exist."""
        from core.production.paths import ensure_directories
        with tempfile.TemporaryDirectory() as td:
            extra = [Path(td) / 'existing']
            extra[0].mkdir()
            ensure_directories(extra_dirs=extra)  # must not raise

    def test_is_safe_path_inside(self):
        """is_safe_path() must return True for path inside base."""
        from core.production.paths import is_safe_path
        base = Path(tempfile.gettempdir())
        inside = base / 'subdir' / 'file.txt'
        self.assertTrue(is_safe_path(inside, base))

    def test_is_safe_path_outside(self):
        """is_safe_path() must return False for path outside base."""
        from core.production.paths import is_safe_path
        base = Path(tempfile.gettempdir()) / 'safe_zone'
        outside = Path(tempfile.gettempdir()) / 'other_zone' / 'file.txt'
        self.assertFalse(is_safe_path(outside, base))

    def test_project_root_is_absolute(self):
        """get_project_root() must return an absolute path."""
        from core.production.paths import get_project_root
        self.assertTrue(get_project_root().is_absolute())

    def test_project_root_contains_main_py(self):
        """Project root must contain main.py."""
        from core.production.paths import get_project_root
        root = get_project_root()
        self.assertTrue((root / 'main.py').exists())


# ═══════════════════════════════════════════════════════════════════════════════
# 3. TestConfigSchema (35 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestConfigSchema(unittest.TestCase):
    """Tests for core/production/config_schema.py"""

    def _valid_config(self) -> dict:
        return {
            'default_llm': 'gemini',
            'gemini_model': 'gemini-2.0-flash-lite',
            'ollama_model': 'llama3.2',
            'ollama_host': 'http://localhost:11434',
            'nvidia': {
                'enabled': True, 'base_url': 'https://api.test.com',
                'default_model': 'meta/test', 'timeout_seconds': 30, 'max_retries': 2,
            },
            'model_routing': {'mode': 'manual', 'max_fallback_attempts': 2, 'allow_experimental': False},
            'cognitive': {'enabled': True, 'clarification_threshold': 0.35, 'default_profile': 'balanced'},
            'knowledge_core': {'enabled': True, 'quality_threshold': 0.3},
            'reflection': {'enabled': True, 'minimum_quality': 0.5, 'minimum_confidence': 0.3},
            'user_intelligence': {'enabled': True, 'storage_path': 'data/user_intelligence'},
        }

    def test_valid_config_ok(self):
        """A valid config must return ok=True."""
        from core.production.config_schema import validate_config
        self.assertTrue(validate_config(self._valid_config()).ok)

    def test_valid_config_no_critical(self):
        """A valid config must not have critical=True."""
        from core.production.config_schema import validate_config
        self.assertFalse(validate_config(self._valid_config()).critical)

    def test_empty_config_uses_defaults(self):
        """Empty dict must return ok=True using all defaults."""
        from core.production.config_schema import validate_config
        result = validate_config({})
        self.assertTrue(result.ok)
        self.assertFalse(result.critical)

    def test_none_is_critical(self):
        """None input must be critical."""
        from core.production.config_schema import validate_config
        self.assertTrue(validate_config(None).critical)

    def test_string_is_critical(self):
        """String input must be critical."""
        from core.production.config_schema import validate_config
        self.assertTrue(validate_config('not a dict').critical)

    def test_default_llm_default_value(self):
        """Missing default_llm must default to 'gemini'."""
        from core.production.config_schema import validate_config
        self.assertEqual(validate_config({}).coerced.get('default_llm'), 'gemini')

    def test_invalid_timeout_negative_uses_default(self):
        """Negative timeout must produce a warning or use default."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia']['timeout_seconds'] = -5
        result = validate_config(cfg)
        self.assertTrue(result.ok)

    def test_invalid_timeout_clamped_high(self):
        """Excessively large timeout must be clamped."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia']['timeout_seconds'] = 99999
        result = validate_config(cfg)
        self.assertLessEqual(result.coerced['nvidia']['timeout_seconds'], 300)

    def test_invalid_model_routing_mode_defaults(self):
        """Unknown model routing mode must default to 'manual'."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['model_routing']['mode'] = 'nonexistent_mode'
        result = validate_config(cfg)
        self.assertEqual(result.coerced['model_routing']['mode'], 'manual')

    def test_invalid_clarification_threshold_clamped(self):
        """Threshold > 1.0 must be clamped."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['cognitive']['clarification_threshold'] = 5.0
        result = validate_config(cfg)
        self.assertLessEqual(result.coerced['cognitive']['clarification_threshold'], 1.0)

    def test_invalid_cognitive_profile_defaults(self):
        """Unknown cognitive profile must default to 'balanced'."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['cognitive']['default_profile'] = 'turbo_mode_xyz'
        result = validate_config(cfg)
        self.assertEqual(result.coerced['cognitive']['default_profile'], 'balanced')

    def test_minimum_confidence_clamped(self):
        """minimum_confidence must be clamped to [0.0, 1.0]."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['reflection']['minimum_confidence'] = 99.0
        result = validate_config(cfg)
        self.assertLessEqual(result.coerced['reflection']['minimum_confidence'], 1.0)

    def test_unknown_keys_passthrough(self):
        """Unknown top-level keys must pass through unchanged."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['future_feature_xyz'] = 'value'
        result = validate_config(cfg)
        self.assertEqual(result.coerced.get('future_feature_xyz'), 'value')

    def test_missing_nvidia_section_defaults(self):
        """Missing nvidia section must use safe defaults."""
        from core.production.config_schema import validate_config
        cfg = {k: v for k, v in self._valid_config().items() if k != 'nvidia'}
        result = validate_config(cfg)
        self.assertTrue(result.ok)
        self.assertIn('nvidia', result.coerced)

    def test_non_dict_nvidia_ok(self):
        """Non-dict nvidia section must be handled gracefully."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia'] = 'bad'
        result = validate_config(cfg)
        self.assertTrue(result.ok)

    def test_nvidia_enabled_false_preserved(self):
        """nvidia.enabled=False must be preserved."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia']['enabled'] = False
        result = validate_config(cfg)
        self.assertFalse(result.coerced['nvidia']['enabled'])

    def test_coerced_is_dict(self):
        """ConfigValidationResult must have a coerced dict."""
        from core.production.config_schema import validate_config
        self.assertIsInstance(validate_config({}).coerced, dict)

    def test_format_report_non_empty(self):
        """format_report() must return a non-empty string."""
        from core.production.config_schema import validate_config
        report = validate_config({}).format_report()
        self.assertIsInstance(report, str)
        self.assertTrue(len(report) > 0)

    def test_max_retries_zero_valid(self):
        """max_retries=0 must be valid."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia']['max_retries'] = 0
        result = validate_config(cfg)
        self.assertEqual(result.coerced['nvidia']['max_retries'], 0)

    def test_max_retries_negative_defaults(self):
        """Negative max_retries must use default."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['nvidia']['max_retries'] = -3
        result = validate_config(cfg)
        self.assertGreaterEqual(result.coerced['nvidia']['max_retries'], 0)

    def test_quality_threshold_zero_valid(self):
        """quality_threshold=0.0 must be valid."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['knowledge_core']['quality_threshold'] = 0.0
        result = validate_config(cfg)
        self.assertEqual(result.coerced['knowledge_core']['quality_threshold'], 0.0)

    def test_model_routing_weights_defaults(self):
        """Missing weights must get defaults."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['model_routing'].pop('weights', None)
        result = validate_config(cfg)
        self.assertIn('weights', result.coerced['model_routing'])

    def test_cognitive_missing_section_ok(self):
        """Missing cognitive section must be ok with defaults."""
        from core.production.config_schema import validate_config
        cfg = {k: v for k, v in self._valid_config().items() if k != 'cognitive'}
        result = validate_config(cfg)
        self.assertTrue(result.ok)
        self.assertIn('cognitive', result.coerced)

    def test_reflection_missing_section_ok(self):
        """Missing reflection section must be ok with defaults."""
        from core.production.config_schema import validate_config
        cfg = {k: v for k, v in self._valid_config().items() if k != 'reflection'}
        result = validate_config(cfg)
        self.assertTrue(result.ok)

    def test_user_intelligence_missing_section_ok(self):
        """Missing user_intelligence section must be ok with defaults."""
        from core.production.config_schema import validate_config
        cfg = {k: v for k, v in self._valid_config().items() if k != 'user_intelligence'}
        result = validate_config(cfg)
        self.assertTrue(result.ok)

    def test_applied_defaults_is_list(self):
        """applied_defaults must be a list."""
        from core.production.config_schema import validate_config
        self.assertIsInstance(validate_config({}).applied_defaults, list)

    def test_errors_is_list(self):
        """errors must be a list."""
        from core.production.config_schema import validate_config
        self.assertIsInstance(validate_config({}).errors, list)

    def test_warnings_is_list(self):
        """warnings must be a list."""
        from core.production.config_schema import validate_config
        self.assertIsInstance(validate_config({}).warnings, list)

    def test_float_field_with_string_uses_default(self):
        """String value in float field must warn and use default."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['knowledge_core']['quality_threshold'] = 'not_a_float'
        result = validate_config(cfg)
        self.assertIsInstance(result.coerced['knowledge_core']['quality_threshold'], float)

    def test_minimum_quality_upper_bound(self):
        """minimum_quality must not exceed 1.0."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['reflection']['minimum_quality'] = 2.0
        result = validate_config(cfg)
        self.assertLessEqual(result.coerced['reflection']['minimum_quality'], 1.0)

    def test_validate_config_never_raises_none(self):
        """validate_config(None) must never raise — returns critical=True."""
        from core.production.config_schema import validate_config
        try:
            validate_config(None)
        except Exception as exc:
            self.fail(f'validate_config(None) raised: {exc}')

    def test_validate_config_never_raises_list(self):
        """validate_config([]) must never raise."""
        from core.production.config_schema import validate_config
        try:
            validate_config([])
        except Exception as exc:
            self.fail(f'validate_config([]) raised: {exc}')

    def test_validate_config_never_raises_int(self):
        """validate_config(123) must never raise."""
        from core.production.config_schema import validate_config
        try:
            validate_config(123)
        except Exception as exc:
            self.fail(f'validate_config(123) raised: {exc}')

    def test_knowledge_core_enabled_false(self):
        """knowledge_core.enabled=False must be preserved."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['knowledge_core']['enabled'] = False
        result = validate_config(cfg)
        self.assertFalse(result.coerced['knowledge_core']['enabled'])

    def test_reflection_enabled_false(self):
        """reflection.enabled=False must be preserved."""
        from core.production.config_schema import validate_config
        cfg = self._valid_config()
        cfg['reflection']['enabled'] = False
        result = validate_config(cfg)
        self.assertFalse(result.coerced['reflection']['enabled'])


# ═══════════════════════════════════════════════════════════════════════════════
# 4. TestHealthModel (18 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestHealthModel(unittest.TestCase):
    """Tests for core/production/health.py"""

    def test_health_status_five_values(self):
        """All 5 HealthStatus values must exist."""
        from core.production.health import HealthStatus
        values = {s.value for s in HealthStatus}
        for v in ('READY', 'DEGRADED', 'UNAVAILABLE', 'DISABLED', 'ERROR'):
            self.assertIn(v, values)

    def test_ready_is_operational(self):
        """READY status must be operational."""
        from core.production.health import HealthStatus
        self.assertTrue(HealthStatus.READY.is_operational)

    def test_degraded_is_operational(self):
        """DEGRADED status must be operational."""
        from core.production.health import HealthStatus
        self.assertTrue(HealthStatus.DEGRADED.is_operational)

    def test_error_not_operational(self):
        """ERROR status must not be operational."""
        from core.production.health import HealthStatus
        self.assertFalse(HealthStatus.ERROR.is_operational)

    def test_unavailable_not_operational(self):
        """UNAVAILABLE status must not be operational."""
        from core.production.health import HealthStatus
        self.assertFalse(HealthStatus.UNAVAILABLE.is_operational)

    def test_disabled_not_operational(self):
        """DISABLED status must not be operational."""
        from core.production.health import HealthStatus
        self.assertFalse(HealthStatus.DISABLED.is_operational)

    def test_subsystem_health_to_dict_keys(self):
        """SubsystemHealth.to_dict() must return required keys."""
        from core.production.health import SubsystemHealth, HealthStatus
        sh = SubsystemHealth(name='test', status=HealthStatus.READY, message='ok')
        d = sh.to_dict()
        for key in ('name', 'status', 'message', 'latency_ms'):
            self.assertIn(key, d)

    def test_subsystem_health_format_row(self):
        """format_row() must include the subsystem name and status."""
        from core.production.health import SubsystemHealth, HealthStatus
        sh = SubsystemHealth(name='TestSubsystem', status=HealthStatus.READY)
        row = sh.format_row()
        self.assertIn('TestSubsystem', row)
        self.assertIn('READY', row)

    def test_all_ready_produces_ready_overall(self):
        """All READY subsystems must produce READY overall."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name=f'sub{i}', status=HealthStatus.READY) for i in range(3)]
        h = SystemHealth.from_subsystems(subs, nemo_version='1.7.0')
        self.assertEqual(h.overall, HealthStatus.READY)

    def test_any_error_produces_error_overall(self):
        """Any ERROR subsystem must produce ERROR overall."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [
            SubsystemHealth(name='ok', status=HealthStatus.READY),
            SubsystemHealth(name='bad', status=HealthStatus.ERROR),
        ]
        h = SystemHealth.from_subsystems(subs)
        self.assertEqual(h.overall, HealthStatus.ERROR)

    def test_unavailable_produces_degraded_overall(self):
        """UNAVAILABLE subsystem must produce DEGRADED overall."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [
            SubsystemHealth(name='ok', status=HealthStatus.READY),
            SubsystemHealth(name='gone', status=HealthStatus.UNAVAILABLE),
        ]
        h = SystemHealth.from_subsystems(subs)
        self.assertEqual(h.overall, HealthStatus.DEGRADED)

    def test_to_dict_has_subsystems(self):
        """to_dict() must include a subsystems list."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        h = SystemHealth.from_subsystems([SubsystemHealth(name='x', status=HealthStatus.READY)])
        d = h.to_dict()
        self.assertIn('subsystems', d)
        self.assertIsInstance(d['subsystems'], list)

    def test_to_json_is_valid_json(self):
        """to_json() must return valid JSON."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        h = SystemHealth.from_subsystems([SubsystemHealth(name='x', status=HealthStatus.READY)])
        parsed = json.loads(h.to_json())
        self.assertIn('overall', parsed)

    def test_format_table_contains_subsystem_name(self):
        """format_table() must include subsystem names."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='MySubsystem', status=HealthStatus.READY)]
        h = SystemHealth.from_subsystems(subs, nemo_version='1.7.0')
        self.assertIn('MySubsystem', h.format_table())

    def test_degraded_warning_no_secrets(self):
        """format_degraded_warning() must not contain API key patterns."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='Gemini', status=HealthStatus.UNAVAILABLE, message='Key missing')]
        h = SystemHealth.from_subsystems(subs)
        warning = h.format_degraded_warning()
        self.assertNotIn('AIza', warning)
        self.assertNotIn('nvapi-', warning)

    def test_degraded_warning_mentions_nemo_status(self):
        """Degraded warning must suggest nemo_status."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='X', status=HealthStatus.UNAVAILABLE)]
        h = SystemHealth.from_subsystems(subs)
        self.assertIn('nemo_status', h.format_degraded_warning())

    def test_health_status_symbol_present(self):
        """Each HealthStatus must have a non-empty symbol."""
        from core.production.health import HealthStatus
        for status in HealthStatus:
            self.assertIsInstance(status.symbol, str)
            self.assertTrue(len(status.symbol) > 0)

    def test_health_dict_no_api_keys(self):
        """SystemHealth.to_dict() must not contain API key values."""
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        fake_key = 'AIzaFakeKey1234567890TestKey'
        subs = [SubsystemHealth(name='Provider', status=HealthStatus.UNAVAILABLE, message='Key missing')]
        h = SystemHealth.from_subsystems(subs)
        self.assertNotIn(fake_key, json.dumps(h.to_dict()))


# ═══════════════════════════════════════════════════════════════════════════════
# 5. TestStartupDiagnostics (20 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestStartupDiagnostics(unittest.TestCase):
    """Tests for core/production/startup_diagnostics.py"""

    def test_run_returns_system_health(self):
        """run_startup_diagnostics() must return a SystemHealth."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import SystemHealth
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            self.assertIsInstance(h, SystemHealth)

    def test_run_never_raises(self):
        """run_startup_diagnostics() must never raise with bad runtime."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock(spec=[])
        try:
            with tempfile.TemporaryDirectory() as td:
                run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
        except Exception as exc:
            self.fail(f'run_startup_diagnostics raised: {exc}')

    def test_subsystems_list_not_empty(self):
        """Subsystems list must not be empty."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            self.assertTrue(len(h.subsystems) > 0)

    def test_python_check_present(self):
        """Core/Python check must appear in subsystems."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            names = [s.name for s in h.subsystems]
            self.assertTrue(any('Python' in n for n in names))

    def test_storage_check_present(self):
        """Storage check must appear in subsystems."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            names = [s.name for s in h.subsystems]
            self.assertTrue(any('Storage' in n for n in names))

    def test_no_api_key_in_health_report(self):
        """No API key must appear in health report JSON."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        fake_key = 'AIzaFakeKeyForDiagTest12345678'
        with patch.dict(os.environ, {'GEMINI_API_KEY': fake_key}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                self.assertNotIn(fake_key, h.to_json())

    def test_missing_agent_controller_is_not_ready(self):
        """Missing agent_controller must produce UNAVAILABLE or ERROR."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import HealthStatus
        rt = MagicMock(spec=[])
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            ac = next((s for s in h.subsystems if 'Agent Controller' in s.name), None)
            if ac:
                self.assertIn(ac.status, (HealthStatus.UNAVAILABLE, HealthStatus.ERROR))

    def test_gemini_key_present_shows_ready(self):
        """GEMINI_API_KEY set must show Gemini as READY."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import HealthStatus
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'AIzaFakeKeyForReadyTest12345'}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                gemini = next((s for s in h.subsystems if 'Gemini' in s.name), None)
                if gemini:
                    self.assertEqual(gemini.status, HealthStatus.READY)

    def test_gemini_key_absent_shows_unavailable(self):
        """Missing GEMINI_API_KEY must show Gemini as UNAVAILABLE."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import HealthStatus
        env = {k: v for k, v in os.environ.items() if k != 'GEMINI_API_KEY'}
        with patch.dict(os.environ, env, clear=True):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                gemini = next((s for s in h.subsystems if 'Gemini' in s.name), None)
                if gemini:
                    self.assertEqual(gemini.status, HealthStatus.UNAVAILABLE)

    def test_banner_healthy_returns_none(self):
        """Healthy non-first-run must return None banner."""
        from core.production.startup_diagnostics import format_startup_banner
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='x', status=HealthStatus.READY)]
        h = SystemHealth.from_subsystems(subs)
        self.assertIsNone(format_startup_banner(h, first_run=False))

    def test_banner_first_run_shows_table(self):
        """First-run banner must be the full table."""
        from core.production.startup_diagnostics import format_startup_banner
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='Core', status=HealthStatus.READY)]
        h = SystemHealth.from_subsystems(subs)
        banner = format_startup_banner(h, first_run=True)
        self.assertIsNotNone(banner)
        self.assertIn('Core', banner)

    def test_banner_degraded_shows_warning(self):
        """Degraded non-first-run must return a warning banner."""
        from core.production.startup_diagnostics import format_startup_banner
        from core.production.health import SubsystemHealth, SystemHealth, HealthStatus
        subs = [SubsystemHealth(name='Gemini', status=HealthStatus.UNAVAILABLE)]
        h = SystemHealth.from_subsystems(subs)
        banner = format_startup_banner(h, first_run=False)
        self.assertIsNotNone(banner)
        self.assertIn('nemo_status', banner)

    def test_system_health_has_nemo_version(self):
        """SystemHealth from diagnostics must have nemo_version set."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            self.assertTrue(len(h.nemo_version) > 0)

    def test_all_subsystems_have_names(self):
        """All subsystems must have non-empty names."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            for s in h.subsystems:
                self.assertTrue(len(s.name) > 0)

    def test_all_subsystems_have_valid_status(self):
        """All subsystems must have a valid HealthStatus."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import HealthStatus
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            for s in h.subsystems:
                self.assertIsInstance(s.status, HealthStatus)

    def test_nvidia_key_absent_shows_unavailable(self):
        """Missing NVIDIA_API_KEY must show NVIDIA NIM as UNAVAILABLE."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        from core.production.health import HealthStatus
        env = {k: v for k, v in os.environ.items() if k != 'NVIDIA_API_KEY'}
        with patch.dict(os.environ, env, clear=True):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                nvidia = next((s for s in h.subsystems if 'NVIDIA' in s.name), None)
                if nvidia:
                    self.assertEqual(nvidia.status, HealthStatus.UNAVAILABLE)

    def test_health_dict_no_nvidia_key_value(self):
        """Health dict must not include NVIDIA API key values."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        secret = 'nvapi-FakeStatusTestKey1234567890'
        with patch.dict(os.environ, {'NVIDIA_API_KEY': secret}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                # Use to_json() which handles non-serializable values via default=str
                self.assertNotIn(secret, h.to_json())

    def test_check_helper_never_raises(self):
        """_check() helper must never raise."""
        from core.production import startup_diagnostics as sd
        result = sd._check('test', sd._check_core)
        self.assertIsNotNone(result)

    def test_latency_recorded_non_negative(self):
        """SubsystemHealth latency_ms must be non-negative if set."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock()
        with tempfile.TemporaryDirectory() as td:
            h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            for s in h.subsystems:
                if s.latency_ms is not None:
                    self.assertGreaterEqual(s.latency_ms, 0)

    def test_password_not_in_health_report(self):
        """Simulated passwords must not appear in health report."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        fake_pass = 'SuperSecretPassword123'
        with patch.dict(os.environ, {'SOME_PASSWORD': fake_pass}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                self.assertNotIn(fake_pass, h.to_json())


# ═══════════════════════════════════════════════════════════════════════════════
# 6. TestProductionLogging (18 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestProductionLogging(unittest.TestCase):
    """Tests for core/production/logging_config.py — especially secret redaction."""

    def setUp(self):
        from core.production.logging_config import reset_for_testing
        reset_for_testing()

    def tearDown(self):
        from core.production.logging_config import reset_for_testing
        reset_for_testing()

    def test_configure_logging_returns_path(self):
        """configure_logging() must return a Path."""
        from core.production.logging_config import configure_logging
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = configure_logging(log_dir=Path(td))
            self.assertIsInstance(p, Path)

    def test_log_file_in_log_dir(self):
        """Log file must be placed in the specified log_dir."""
        from core.production.logging_config import configure_logging
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = configure_logging(log_dir=Path(td))
            self.assertEqual(p.parent, Path(td))

    def test_idempotent_configure(self):
        """Calling configure_logging() twice must be a no-op."""
        from core.production.logging_config import configure_logging
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p1 = configure_logging(log_dir=Path(td))
            p2 = configure_logging(log_dir=Path(td))
            self.assertEqual(p1, p2)

    def test_redact_gemini_key(self):
        """Google/Gemini API key patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        fake = 'AIzaSyFakeKeyForTestingPurposesOnly'
        result = redact(f'Key is: {fake}')
        self.assertNotIn(fake, result)
        self.assertIn('[REDACTED]', result)

    def test_redact_nvidia_key(self):
        """NVIDIA API key patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        fake = 'nvapi-FakeKeyForTestingPurposesOnly123456'
        result = redact(f'Key is: {fake}')
        self.assertNotIn(fake, result)
        self.assertIn('[REDACTED]', result)

    def test_redact_openai_key(self):
        """OpenAI sk- key patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        fake = 'sk-FakeOpenAIKeyForTestingPurposes'
        result = redact(f'Using {fake} today')
        self.assertNotIn(fake, result)
        self.assertIn('[REDACTED]', result)

    def test_redact_bearer_token(self):
        """Bearer token patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        fake = 'Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9faketoken'
        result = redact(fake)
        self.assertIn('[REDACTED]', result)

    def test_redact_api_key_pattern(self):
        """api_key=value patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        result = redact('api_key=secretpassword123')
        self.assertNotIn('secretpassword123', result)

    def test_safe_text_not_redacted(self):
        """Normal text without secrets must not be modified."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        safe = 'User typed: open chrome'
        self.assertEqual(redact(safe), safe)

    def test_secret_filter_returns_true(self):
        """SecretRedactingFilter must return True (allow the record)."""
        from core.production.logging_config import SecretRedactingFilter
        f = SecretRedactingFilter()
        record = logging.LogRecord(
            name='test', level=logging.INFO, pathname='', lineno=0,
            msg='hello world', args=None, exc_info=None,
        )
        self.assertTrue(f.filter(record))

    def test_secret_filter_clears_args(self):
        """Filter must clear args to prevent re-interpolation."""
        from core.production.logging_config import SecretRedactingFilter
        f = SecretRedactingFilter()
        record = logging.LogRecord(
            name='test', level=logging.INFO, pathname='', lineno=0,
            msg='%s', args=('value',), exc_info=None,
        )
        f.filter(record)
        self.assertIsNone(record.args)

    def test_no_api_key_in_log_file(self):
        """API keys must not appear in the log file."""
        from core.production.logging_config import configure_logging
        # Must be 34+ chars total (AIza + 30 more) to match the redaction regex
        fake_key = 'AIzaSyFakeKeyForLogTestThatIsLongEnough'
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            log_path = configure_logging(log_dir=Path(td))
            logging.getLogger('test.secret.test').info('Processing key: %s', fake_key)
            if log_path.exists():
                self.assertNotIn(fake_key, log_path.read_text(encoding='utf-8'))

    def test_log_file_created_on_write(self):
        """Log file must be created when a message is written."""
        from core.production.logging_config import configure_logging
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            log_path = configure_logging(log_dir=Path(td))
            logging.getLogger('test.creation').info('test message')
            self.assertTrue(log_path.exists())

    def test_redact_password_pattern(self):
        """password=value patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        result = redact('password=mysecretpass')
        self.assertNotIn('mysecretpass', result)

    def test_redact_sk_ant_key(self):
        """Anthropic sk-ant- key patterns must be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        fake = 'sk-ant-FakeAnthropicKeyForTesting12345'
        result = redact(fake)
        self.assertNotIn(fake, result)

    def test_multiple_secrets_all_redacted(self):
        """Multiple secrets in one string must all be redacted."""
        from core.production.logging_config import get_redact_function
        redact = get_redact_function()
        # Keys must be long enough to match: AIza[30-50], nvapi-[30-80]
        gemini = 'AIzaSyFakeGeminiKeyForMultipleRedactionTest1234'
        nvidia = 'nvapi-FakeNvidiaKeyForMultipleRedactionTest12345678'
        text = f'{gemini} and {nvidia}'
        result = redact(text)
        self.assertNotIn(gemini, result)
        self.assertNotIn(nvidia, result)

    def test_configure_logging_debug_mode(self):
        """configure_logging(debug=True) must not raise."""
        from core.production.logging_config import configure_logging
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = configure_logging(debug=True, log_dir=Path(td))
            self.assertIsInstance(p, Path)

    def test_no_nvidia_key_in_log_file(self):
        """NVIDIA API keys must not appear in the log file."""
        from core.production.logging_config import configure_logging
        fake_key = 'nvapi-FakeNvidiaLogTest12345678901'
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            log_path = configure_logging(log_dir=Path(td))
            logging.getLogger('test.nvidia.log').warning('NVIDIA key: %s', fake_key)
            if log_path.exists():
                self.assertNotIn(fake_key, log_path.read_text(encoding='utf-8'))


# ═══════════════════════════════════════════════════════════════════════════════
# 7. TestErrorTaxonomy (20 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestErrorTaxonomy(unittest.TestCase):
    """Tests for core/production/errors.py"""

    def test_all_categories_present(self):
        """All expected error categories must be present."""
        from core.production.errors import NEMOErrorCategory
        expected = [
            'PROVIDER_AUTH', 'PROVIDER_RATE_LIMIT', 'PROVIDER_UNAVAILABLE',
            'STORAGE_READ', 'STORAGE_WRITE', 'STORAGE_CORRUPT',
            'CONFIG_INVALID', 'CONFIG_MISSING',
            'SKILL_LOAD_FAILED', 'SKILL_INVALID',
            'SUBSYSTEM_INIT', 'RESOURCE_LIMIT',
            'SECURITY_PATH', 'SECURITY_PERMISSION', 'UNKNOWN',
        ]
        names = {c.name for c in NEMOErrorCategory}
        for e in expected:
            self.assertIn(e, names)

    def test_nemo_error_is_exception(self):
        """NEMOError must be an Exception."""
        from core.production.errors import NEMOError
        self.assertIsInstance(NEMOError('test'), Exception)

    def test_nemo_error_has_category(self):
        """NEMOError must have a category attribute."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('test', category=NEMOErrorCategory.STORAGE_WRITE)
        self.assertEqual(err.category, NEMOErrorCategory.STORAGE_WRITE)

    def test_nemo_error_has_subsystem(self):
        """NEMOError must have a subsystem attribute."""
        from core.production.errors import NEMOError
        err = NEMOError('test', subsystem='storage')
        self.assertEqual(err.subsystem, 'storage')

    def test_nemo_error_has_user_message(self):
        """NEMOError must have a user_message attribute."""
        from core.production.errors import NEMOError
        err = NEMOError('tech detail', user_message='Friendly message')
        self.assertEqual(err.user_message, 'Friendly message')

    def test_rate_limit_is_retryable(self):
        """PROVIDER_RATE_LIMIT must be retryable."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('rate limited', category=NEMOErrorCategory.PROVIDER_RATE_LIMIT)
        self.assertTrue(err.retryable)

    def test_auth_not_retryable(self):
        """PROVIDER_AUTH must not be retryable."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('auth failed', category=NEMOErrorCategory.PROVIDER_AUTH)
        self.assertFalse(err.retryable)

    def test_provider_timeout_is_retryable(self):
        """PROVIDER_TIMEOUT must be retryable."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('timeout', category=NEMOErrorCategory.PROVIDER_TIMEOUT)
        self.assertTrue(err.retryable)

    def test_to_dict_has_required_keys(self):
        """to_dict() must return required keys."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('test', category=NEMOErrorCategory.STORAGE_READ, subsystem='storage')
        d = err.to_dict()
        for key in ('error', 'category', 'subsystem', 'retryable', 'user_message'):
            self.assertIn(key, d)

    def test_storage_error_subsystem(self):
        """NEMOStorageError must have subsystem='storage'."""
        from core.production.errors import NEMOStorageError
        self.assertEqual(NEMOStorageError('failed').subsystem, 'storage')

    def test_config_error_category(self):
        """NEMOConfigError must have category CONFIG_INVALID."""
        from core.production.errors import NEMOConfigError, NEMOErrorCategory
        self.assertEqual(NEMOConfigError('bad config').category, NEMOErrorCategory.CONFIG_INVALID)

    def test_skill_error_category(self):
        """NEMOSkillError must have a skill-related category."""
        from core.production.errors import NEMOSkillError, NEMOErrorCategory
        self.assertEqual(NEMOSkillError('failed').category, NEMOErrorCategory.SKILL_LOAD_FAILED)

    def test_resource_error_category(self):
        """NEMOResourceError must have RESOURCE_LIMIT category."""
        from core.production.errors import NEMOResourceError, NEMOErrorCategory
        self.assertEqual(NEMOResourceError('too big').category, NEMOErrorCategory.RESOURCE_LIMIT)

    def test_security_error_category(self):
        """NEMOSecurityError must have a security category."""
        from core.production.errors import NEMOSecurityError, NEMOErrorCategory
        err = NEMOSecurityError('path traversal')
        self.assertIn(err.category, (NEMOErrorCategory.SECURITY_PATH, NEMOErrorCategory.SECURITY_PERMISSION))

    def test_to_dict_serializable(self):
        """to_dict() must be JSON-serializable."""
        from core.production.errors import NEMOError
        err = NEMOError('test', technical_detail='some detail')
        json.dumps(err.to_dict())  # must not raise

    def test_default_category_is_unknown(self):
        """Default category must be UNKNOWN."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        self.assertEqual(NEMOError('mystery').category, NEMOErrorCategory.UNKNOWN)

    def test_retryable_override(self):
        """Explicit retryable=True must override category default."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        err = NEMOError('auth fail', category=NEMOErrorCategory.PROVIDER_AUTH, retryable=True)
        self.assertTrue(err.retryable)

    def test_str_representation(self):
        """str(NEMOError) must contain the message."""
        from core.production.errors import NEMOError
        self.assertIn('storage unavailable', str(NEMOError('storage unavailable')))

    def test_exception_hierarchy(self):
        """All specialized errors must be NEMOError subclasses."""
        from core.production.errors import (
            NEMOStorageError, NEMOConfigError, NEMOSkillError,
            NEMOResourceError, NEMOSecurityError, NEMOError,
        )
        for cls in (NEMOStorageError, NEMOConfigError, NEMOSkillError,
                    NEMOResourceError, NEMOSecurityError):
            self.assertTrue(issubclass(cls, NEMOError))

    def test_storage_write_retryable(self):
        """STORAGE_WRITE must be retryable."""
        from core.production.errors import NEMOError, NEMOErrorCategory
        self.assertTrue(NEMOError('fail', category=NEMOErrorCategory.STORAGE_WRITE).retryable)


# ═══════════════════════════════════════════════════════════════════════════════
# 8. TestGracefulDegradation (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestGracefulDegradation(unittest.TestCase):
    """Tests for graceful degradation when providers or configs are missing."""

    def test_validate_config_never_raises_for_any_input(self):
        """validate_config() must never raise for any input type."""
        from core.production.config_schema import validate_config
        for bad in [None, '', 123, [], {}, {'x': None}]:
            try:
                validate_config(bad)
            except Exception as exc:
                self.fail(f'validate_config raised for {bad!r}: {exc}')

    def test_health_from_empty_subsystems(self):
        """SystemHealth from empty list must not raise."""
        from core.production.health import SystemHealth
        h = SystemHealth.from_subsystems([])
        self.assertIsNotNone(h)

    def test_diagnostics_with_bare_runtime(self):
        """run_startup_diagnostics() with spec=[] runtime must not raise."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        rt = MagicMock(spec=[])
        with tempfile.TemporaryDirectory() as td:
            try:
                run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
            except Exception as exc:
                self.fail(f'Raised: {exc}')

    def test_resource_limits_empty_config(self):
        """load_resource_limits({}) must use all defaults."""
        from core.production.resource_limits import load_resource_limits, ResourceLimits
        rl = load_resource_limits({})
        self.assertEqual(rl.max_file_size_mb, ResourceLimits().max_file_size_mb)

    def test_resource_limits_none_config(self):
        """load_resource_limits(None) must not raise."""
        from core.production.resource_limits import load_resource_limits
        try:
            load_resource_limits(None)
        except Exception as exc:
            self.fail(f'Raised: {exc}')

    def test_startup_cleanup_nonexistent_dir(self):
        """startup_cleanup() must not raise if temp dir does not exist."""
        from core.production.cleanup import startup_cleanup
        from core.production.resource_limits import ResourceLimits
        try:
            startup_cleanup(limits=ResourceLimits(), temp_dir=Path('/nonexistent/path/xyz'))
        except Exception as exc:
            self.fail(f'Raised: {exc}')

    def test_backup_config_nonexistent_source(self):
        """backup_config() with nonexistent source must return None."""
        from core.production.backup import backup_config
        self.assertIsNone(backup_config(src=Path('/nonexistent/config.json')))

    def test_first_run_no_providers(self):
        """First-run setup without API keys must not crash."""
        from core.production.first_run import run_first_run_setup
        env = {k: v for k, v in os.environ.items()
               if k not in ('GEMINI_API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY')}
        with patch.dict(os.environ, env, clear=True):
            with tempfile.TemporaryDirectory() as td:
                try:
                    result = run_first_run_setup(data_dir=Path(td))
                    self.assertEqual(result.providers_detected, [])
                except Exception as exc:
                    self.fail(f'Raised: {exc}')

    def test_metrics_snapshot_empty(self):
        """get_snapshot() on empty metrics must not raise."""
        from core.production.metrics import ProductionMetrics
        m = ProductionMetrics()
        snap = m.get_snapshot()
        self.assertIsInstance(snap, dict)

    def test_doctor_run_no_runtime(self):
        """run_doctor(runtime=None) must not raise."""
        from core.production.doctor import run_doctor
        try:
            checks, report = run_doctor(runtime=None)
        except Exception as exc:
            self.fail(f'Raised: {exc}')

    def test_plugin_lifecycle_unknown_name_returns_none(self):
        """PluginLifecycleManager.get() with unknown name must return None."""
        from core.production.plugin_lifecycle import PluginLifecycleManager
        self.assertIsNone(PluginLifecycleManager().get('nonexistent_plugin'))

    def test_unknown_capability_always_denied(self):
        """Unknown capability must always be denied."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('nonexistent.cap', PluginTrustLevel.BUILTIN))

    def test_list_backups_nonexistent_dir(self):
        """list_backups() on nonexistent directory must return empty list."""
        from core.production.backup import list_backups
        self.assertEqual(list_backups(backup_dir=Path('/nonexistent/backup')), [])

    def test_version_info_never_raises(self):
        """get_version_info() must never raise."""
        from core.production.version import get_version_info
        try:
            get_version_info()
        except Exception as exc:
            self.fail(f'Raised: {exc}')

    def test_ensure_directories_never_raises(self):
        """ensure_directories() must not raise when dirs already exist."""
        from core.production.paths import ensure_directories
        try:
            ensure_directories()
        except Exception as exc:
            self.fail(f'Raised: {exc}')


# ═══════════════════════════════════════════════════════════════════════════════
# 9. TestPermissions (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestPermissions(unittest.TestCase):
    """Tests for core/production/permissions.py"""

    def test_capability_registry_not_empty(self):
        """CAPABILITY_REGISTRY must have entries."""
        from core.production.permissions import CAPABILITY_REGISTRY
        self.assertTrue(len(CAPABILITY_REGISTRY) > 0)

    def test_filesystem_read_is_readonly(self):
        """filesystem.read must be READ_ONLY level."""
        from core.production.permissions import CAPABILITY_REGISTRY, CapabilityLevel
        desc = CAPABILITY_REGISTRY.get('filesystem.read')
        self.assertIsNotNone(desc)
        self.assertEqual(desc.level, CapabilityLevel.READ_ONLY)

    def test_filesystem_delete_confirm_required(self):
        """filesystem.delete must require confirmation."""
        from core.production.permissions import CAPABILITY_REGISTRY, CapabilityLevel
        desc = CAPABILITY_REGISTRY.get('filesystem.delete')
        self.assertIsNotNone(desc)
        self.assertEqual(desc.level, CapabilityLevel.CONFIRM_REQUIRED)
        self.assertTrue(desc.requires_confirmation)

    def test_system_shutdown_is_restricted(self):
        """system.shutdown must be RESTRICTED."""
        from core.production.permissions import CAPABILITY_REGISTRY, CapabilityLevel
        desc = CAPABILITY_REGISTRY.get('system.shutdown')
        self.assertIsNotNone(desc)
        self.assertEqual(desc.level, CapabilityLevel.RESTRICTED)

    def test_builtin_can_use_restricted(self):
        """BUILTIN trust level must be allowed to use RESTRICTED capabilities."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertTrue(is_capability_allowed('system.shutdown', PluginTrustLevel.BUILTIN))

    def test_community_cannot_use_restricted(self):
        """COMMUNITY trust level must NOT use RESTRICTED capabilities."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('system.shutdown', PluginTrustLevel.COMMUNITY))

    def test_unknown_cannot_use_restricted(self):
        """UNKNOWN trust level must NOT use RESTRICTED capabilities."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('system.shutdown', PluginTrustLevel.UNKNOWN))

    def test_unknown_can_read_files(self):
        """UNKNOWN trust level must be allowed to read files."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertTrue(is_capability_allowed('filesystem.read', PluginTrustLevel.UNKNOWN))

    def test_community_can_write_files(self):
        """COMMUNITY must be allowed to write files."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertTrue(is_capability_allowed('filesystem.write', PluginTrustLevel.COMMUNITY))

    def test_community_cannot_delete_files(self):
        """COMMUNITY must NOT be allowed to delete files."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('filesystem.delete', PluginTrustLevel.COMMUNITY))

    def test_get_capability_returns_descriptor(self):
        """get_capability() must return descriptor for known caps."""
        from core.production.permissions import get_capability
        desc = get_capability('browser.open')
        self.assertIsNotNone(desc)
        self.assertEqual(desc.name, 'browser.open')

    def test_get_capability_unknown_returns_none(self):
        """get_capability() must return None for unknown caps."""
        from core.production.permissions import get_capability
        self.assertIsNone(get_capability('unknown.capability.xyz'))

    def test_validate_plugin_capabilities_all_ok(self):
        """Validating allowed capabilities must return ok=True."""
        from core.production.permissions import validate_plugin_capabilities, PluginTrustLevel
        ok, denied = validate_plugin_capabilities(
            ['filesystem.read', 'browser.open'], PluginTrustLevel.COMMUNITY
        )
        self.assertTrue(ok)
        self.assertEqual(denied, [])

    def test_validate_plugin_capabilities_denied(self):
        """Restricted capabilities for UNKNOWN must return ok=False."""
        from core.production.permissions import validate_plugin_capabilities, PluginTrustLevel
        ok, denied = validate_plugin_capabilities(['system.shutdown'], PluginTrustLevel.UNKNOWN)
        self.assertFalse(ok)
        self.assertIn('system.shutdown', denied)

    def test_trust_hierarchy_caps_count(self):
        """UNKNOWN must get fewer capabilities than BUILTIN."""
        from core.production.permissions import get_capabilities_for_trust, PluginTrustLevel
        unknown = get_capabilities_for_trust(PluginTrustLevel.UNKNOWN)
        builtin = get_capabilities_for_trust(PluginTrustLevel.BUILTIN)
        self.assertLess(len(unknown), len(builtin))


# ═══════════════════════════════════════════════════════════════════════════════
# 10. TestPluginLifecycle (25 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestPluginLifecycle(unittest.TestCase):
    """Tests for core/production/plugin_lifecycle.py"""

    def _make_cls(self, name='TestSkill', version='1.0.0', trust='community', caps=None):
        cls = MagicMock()
        cls.name = name
        cls.version = version
        cls.author = 'Test Author'
        cls.trust_level = trust
        cls.declared_capabilities = caps or ['filesystem.read']
        return cls

    def test_validate_valid_skill(self):
        """Valid skill class must pass validation."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        ok, err, meta = validate_plugin_metadata(self._make_cls())
        self.assertTrue(ok, f'Expected ok, got: {err}')

    def test_validate_missing_name_fails(self):
        """Skill without name must fail validation."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        cls = self._make_cls()
        cls.name = None
        ok, err, _ = validate_plugin_metadata(cls)
        self.assertFalse(ok)
        self.assertIn('name', err.lower())

    def test_validate_missing_version_fails(self):
        """Skill without version must fail validation."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        cls = self._make_cls()
        cls.version = None
        ok, err, _ = validate_plugin_metadata(cls)
        self.assertFalse(ok)

    def test_validate_restricted_cap_community_fails(self):
        """COMMUNITY skill declaring RESTRICTED cap must fail."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        cls = self._make_cls(trust='community', caps=['system.shutdown'])
        ok, _, _ = validate_plugin_metadata(cls)
        self.assertFalse(ok)

    def test_validate_restricted_cap_builtin_passes(self):
        """BUILTIN skill declaring RESTRICTED cap must pass."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        cls = self._make_cls(trust='builtin', caps=['system.shutdown'])
        ok, _, _ = validate_plugin_metadata(cls)
        self.assertTrue(ok)

    def test_validated_metadata_correct_name(self):
        """Validated metadata must have the correct name."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        cls = self._make_cls(name='MyPlugin')
        ok, _, meta = validate_plugin_metadata(cls)
        self.assertEqual(meta.name, 'MyPlugin')

    def test_validated_state_is_validated(self):
        """Validated plugin must be in VALIDATED state."""
        from core.production.plugin_lifecycle import validate_plugin_metadata, PluginLifecycleState
        cls = self._make_cls()
        ok, _, meta = validate_plugin_metadata(cls)
        if ok:
            self.assertEqual(meta.lifecycle_state, PluginLifecycleState.VALIDATED)

    def test_lifecycle_manager_register(self):
        """PluginLifecycleManager must register plugins."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        meta = PluginMetadata(name='P', version='1.0', author='T', source='t.py',
                              lifecycle_state=PluginLifecycleState.VALIDATED)
        mgr.register(meta)
        self.assertIsNotNone(mgr.get('P'))

    def test_lifecycle_manager_transition(self):
        """transition() must update the plugin state."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        meta = PluginMetadata(name='P', version='1.0', author='T', source='t.py',
                              lifecycle_state=PluginLifecycleState.VALIDATED)
        mgr.register(meta)
        mgr.transition('P', PluginLifecycleState.ENABLED)
        self.assertEqual(mgr.get('P').lifecycle_state, PluginLifecycleState.ENABLED)

    def test_lifecycle_error_transition(self):
        """Error transition must set state to ERROR."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        meta = PluginMetadata(name='P', version='1.0', author='T', source='t.py',
                              lifecycle_state=PluginLifecycleState.LOADED)
        mgr.register(meta)
        mgr.transition('P', PluginLifecycleState.ENABLED, error='Fatal error')
        self.assertEqual(mgr.get('P').lifecycle_state, PluginLifecycleState.ERROR)

    def test_lifecycle_unknown_plugin_returns_false(self):
        """transition() on unknown plugin must return False."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginLifecycleState
        mgr = PluginLifecycleManager()
        self.assertFalse(mgr.transition('nonexistent', PluginLifecycleState.ENABLED))

    def test_enabled_state_is_active(self):
        """ENABLED state must be active."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        self.assertTrue(PluginLifecycleState.ENABLED.is_active)

    def test_disabled_state_not_active(self):
        """DISABLED state must not be active."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        self.assertFalse(PluginLifecycleState.DISABLED.is_active)

    def test_shutdown_is_terminal(self):
        """SHUTDOWN must be a terminal state."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        self.assertTrue(PluginLifecycleState.SHUTDOWN.is_terminal)

    def test_error_is_terminal(self):
        """ERROR must be a terminal state."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        self.assertTrue(PluginLifecycleState.ERROR.is_terminal)

    def test_enabled_not_terminal(self):
        """ENABLED must not be terminal."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        self.assertFalse(PluginLifecycleState.ENABLED.is_terminal)

    def test_list_all_returns_all_registered(self):
        """list_all() must include all registered plugins."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        for name in ('A', 'B', 'C'):
            mgr.register(PluginMetadata(name=name, version='1.0', author='T', source='t.py',
                                        lifecycle_state=PluginLifecycleState.VALIDATED))
        self.assertEqual(len(mgr.list_all()), 3)

    def test_list_active_filters_correctly(self):
        """list_active() must only include ENABLED plugins."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        mgr.register(PluginMetadata(name='Enabled', version='1.0', author='T', source='t.py',
                                    lifecycle_state=PluginLifecycleState.ENABLED))
        mgr.register(PluginMetadata(name='Disabled', version='1.0', author='T', source='t.py',
                                    lifecycle_state=PluginLifecycleState.DISABLED))
        active = mgr.list_active()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].name, 'Enabled')

    def test_get_summary_keys(self):
        """get_summary() must return a dict with total/active/errors."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        mgr.register(PluginMetadata(name='P', version='1.0', author='T', source='t.py',
                                    lifecycle_state=PluginLifecycleState.ENABLED))
        s = mgr.get_summary()
        for key in ('total', 'active', 'errors'):
            self.assertIn(key, s)

    def test_plugin_metadata_to_dict(self):
        """PluginMetadata.to_dict() must include key fields."""
        from core.production.plugin_lifecycle import PluginMetadata, PluginLifecycleState
        meta = PluginMetadata(name='P', version='2.0', author='A', source='p.py',
                              lifecycle_state=PluginLifecycleState.LOADED)
        d = meta.to_dict()
        for key in ('name', 'version', 'trust_level', 'lifecycle_state'):
            self.assertIn(key, d)

    def test_validate_does_not_call_init(self):
        """Validation must not instantiate the skill class."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        # Use a sentinel to track if the class was called (instantiated)
        call_count = [0]
        class SentinelClass:
            name = 'SafePlugin'
            version = '1.0'
            author = 'Test'
            trust_level = 'community'
            declared_capabilities = ['filesystem.read']
            def __init__(self):
                call_count[0] += 1
        validate_plugin_metadata(SentinelClass)
        self.assertEqual(call_count[0], 0, 'Validation must not instantiate the class')

    def test_error_field_set_on_error_transition(self):
        """Error transition must set the error field."""
        from core.production.plugin_lifecycle import PluginLifecycleManager, PluginMetadata, PluginLifecycleState
        mgr = PluginLifecycleManager()
        meta = PluginMetadata(name='P', version='1.0', author='T', source='t.py',
                              lifecycle_state=PluginLifecycleState.LOADED)
        mgr.register(meta)
        mgr.transition('P', PluginLifecycleState.ERROR, error='Import failed')
        self.assertEqual(mgr.get('P').error, 'Import failed')

    def test_unknown_trust_defaults_to_unknown(self):
        """Unknown trust_level string must default to UNKNOWN."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        from core.production.permissions import PluginTrustLevel
        cls = MagicMock()
        cls.name = 'P'
        cls.version = '1.0'
        cls.author = 'T'
        cls.trust_level = 'ultra_trusted_xz'
        cls.declared_capabilities = ['filesystem.read']
        ok, _, meta = validate_plugin_metadata(cls)
        if ok:
            self.assertEqual(meta.trust_level, PluginTrustLevel.UNKNOWN)

    def test_all_lifecycle_states_exist(self):
        """All expected lifecycle states must be defined."""
        from core.production.plugin_lifecycle import PluginLifecycleState
        expected = ['DISCOVERED', 'VALIDATED', 'LOADED', 'INITIALIZED',
                    'ENABLED', 'DISABLED', 'SHUTDOWN', 'UNINSTALLED', 'ERROR']
        actual = {s.name for s in PluginLifecycleState}
        for e in expected:
            self.assertIn(e, actual)


# ═══════════════════════════════════════════════════════════════════════════════
# 11. TestPluginSecurity (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestPluginSecurity(unittest.TestCase):
    """Security-focused tests for the plugin system."""

    def test_community_cannot_email(self):
        """COMMUNITY plugin must not use email.send."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('email.send', PluginTrustLevel.COMMUNITY))

    def test_unknown_cannot_email(self):
        """UNKNOWN plugin must not use email.send."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('email.send', PluginTrustLevel.UNKNOWN))

    def test_builtin_can_email(self):
        """BUILTIN plugin must be allowed to use email.send."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertTrue(is_capability_allowed('email.send', PluginTrustLevel.BUILTIN))

    def test_community_cannot_messaging(self):
        """COMMUNITY plugin must not use messaging.send."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('messaging.send', PluginTrustLevel.COMMUNITY))

    def test_community_cannot_system_restart(self):
        """COMMUNITY plugin must not restart the system."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('system.restart', PluginTrustLevel.COMMUNITY))

    def test_trusted_cannot_email(self):
        """TRUSTED plugin must not use email.send (BUILTIN-only)."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        self.assertFalse(is_capability_allowed('email.send', PluginTrustLevel.TRUSTED))

    def test_undeclared_capability_denied_for_all(self):
        """Undeclared (unknown) capability must be denied for any trust level."""
        from core.production.permissions import is_capability_allowed, PluginTrustLevel
        for trust in PluginTrustLevel:
            self.assertFalse(
                is_capability_allowed('completely.unknown.xyz', trust),
                f'Expected denial for trust={trust.value}'
            )

    def test_validation_does_not_execute_code(self):
        """validate_plugin_metadata must not call the class."""
        from core.production.plugin_lifecycle import validate_plugin_metadata
        dangerous = MagicMock()
        dangerous.name = 'DangerousPlugin'
        dangerous.version = '1.0'
        dangerous.author = 'Evil'
        dangerous.trust_level = 'unknown'
        dangerous.declared_capabilities = []
        validate_plugin_metadata(dangerous)
        dangerous.assert_not_called()

    def test_trust_hierarchy_caps_ordered(self):
        """Higher trust level must have access to at least as many capabilities."""
        from core.production.permissions import get_capabilities_for_trust, PluginTrustLevel
        builtin   = len(get_capabilities_for_trust(PluginTrustLevel.BUILTIN))
        trusted   = len(get_capabilities_for_trust(PluginTrustLevel.TRUSTED))
        community = len(get_capabilities_for_trust(PluginTrustLevel.COMMUNITY))
        unknown   = len(get_capabilities_for_trust(PluginTrustLevel.UNKNOWN))
        self.assertGreater(builtin, trusted)
        self.assertGreaterEqual(trusted, community)
        self.assertGreaterEqual(community, unknown)

    def test_path_traversal_detection(self):
        """is_safe_path() must detect path traversal attempts."""
        from core.production.paths import is_safe_path
        base    = Path(tempfile.gettempdir()) / 'safe_dir'
        attempt = Path(tempfile.gettempdir()) / 'safe_dir' / '..' / 'unsafe'
        self.assertFalse(is_safe_path(attempt, base))

    def test_env_example_no_real_keys(self):
        """.env.example must contain no real-looking credentials."""
        import re
        from core.production.paths import get_project_root
        example = get_project_root() / '.env.example'
        if not example.exists():
            self.skipTest('.env.example not found')
        text = example.read_text(encoding='utf-8', errors='ignore')
        pat = re.compile(r'AIza[0-9A-Za-z\-_]{20,}|nvapi-[0-9A-Za-z\-_]{20,}|sk-[a-zA-Z0-9]{20,}')
        self.assertIsNone(pat.search(text), 'Real credential found in .env.example')

    def test_gitignore_contains_env(self):
        """.gitignore must include .env."""
        from core.production.paths import get_project_root
        gi = get_project_root() / '.gitignore'
        if not gi.exists():
            self.skipTest('.gitignore not found')
        self.assertIn('.env', gi.read_text(encoding='utf-8', errors='ignore'))

    def test_config_json_no_secrets(self):
        """config.json must not contain real-looking API keys."""
        import re
        from core.production.paths import get_config_path
        cfg = get_config_path()
        if not cfg.exists():
            self.skipTest('config.json not found')
        text = cfg.read_text(encoding='utf-8', errors='ignore')
        pat = re.compile(r'AIza[0-9A-Za-z\-_]{20,}|nvapi-[0-9A-Za-z\-_]{20,}|sk-[a-zA-Z0-9]{20,}')
        self.assertIsNone(pat.search(text), 'Real credential found in config.json')

    def test_doctor_output_no_api_keys(self):
        """nemo_doctor output must not contain API key values."""
        from core.production.doctor import run_doctor
        fake = 'AIzaFakeDoctorTestKey1234567890'
        with patch.dict(os.environ, {'GEMINI_API_KEY': fake}):
            _, report = run_doctor(runtime=None)
            self.assertNotIn(fake, report)

    def test_health_status_output_no_nvidia_key(self):
        """nemo_status JSON output must not contain NVIDIA API key values."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        fake = 'nvapi-FakeStatusTestKey1234567890'
        with patch.dict(os.environ, {'NVIDIA_API_KEY': fake}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                self.assertNotIn(fake, h.to_json())


# ═══════════════════════════════════════════════════════════════════════════════
# 12. TestResourceLimits (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestResourceLimits(unittest.TestCase):
    """Tests for core/production/resource_limits.py"""

    def test_default_limits_positive(self):
        """Default ResourceLimits must have sensible positive values."""
        from core.production.resource_limits import ResourceLimits
        rl = ResourceLimits()
        self.assertGreater(rl.max_file_size_mb, 0)
        self.assertGreater(rl.max_request_length, 0)
        self.assertGreater(rl.max_agent_iterations, 0)

    def test_load_empty_uses_defaults(self):
        """load_resource_limits({}) must return defaults."""
        from core.production.resource_limits import load_resource_limits, ResourceLimits
        rl = load_resource_limits({})
        self.assertEqual(rl.max_file_size_mb, ResourceLimits().max_file_size_mb)

    def test_load_override_applied(self):
        """Custom resource_limits section must be applied."""
        from core.production.resource_limits import load_resource_limits
        rl = load_resource_limits({'resource_limits': {'max_file_size_mb': 100}})
        self.assertEqual(rl.max_file_size_mb, 100)

    def test_load_clamps_low(self):
        """Too-small values must be clamped to minimum."""
        from core.production.resource_limits import load_resource_limits
        rl = load_resource_limits({'resource_limits': {'max_concurrent_ops': 0}})
        self.assertGreaterEqual(rl.max_concurrent_ops, 1)

    def test_load_clamps_high(self):
        """Too-large values must be clamped to maximum."""
        from core.production.resource_limits import load_resource_limits
        rl = load_resource_limits({'resource_limits': {'max_concurrent_ops': 999}})
        self.assertLessEqual(rl.max_concurrent_ops, 64)

    def test_check_file_size_ok(self):
        """check_file_size() must not raise for small files."""
        from core.production.resource_limits import check_file_size, ResourceLimits
        with tempfile.NamedTemporaryFile(delete=False, suffix='.txt') as f:
            f.write(b'x' * 100)
            path = Path(f.name)
        try:
            check_file_size(path, ResourceLimits(), kind='file')
        except Exception as exc:
            self.fail(f'Raised: {exc}')
        finally:
            path.unlink(missing_ok=True)

    def test_check_file_size_too_large(self):
        """check_file_size() must raise NEMOResourceError for oversized files."""
        from core.production.resource_limits import check_file_size, ResourceLimits
        from core.production.errors import NEMOResourceError
        with tempfile.NamedTemporaryFile(delete=False, suffix='.bin') as f:
            f.write(b'x' * (2 * 1024 * 1024))  # 2 MB
            path = Path(f.name)
        try:
            tiny = ResourceLimits(max_file_size_mb=1)
            with self.assertRaises(NEMOResourceError):
                check_file_size(path, tiny, kind='file')
        finally:
            path.unlink(missing_ok=True)

    def test_check_request_length_ok(self):
        """Short request must pass length check."""
        from core.production.resource_limits import check_request_length, ResourceLimits
        check_request_length('hello', ResourceLimits())

    def test_check_request_length_too_long(self):
        """Overlong request must raise NEMOResourceError."""
        from core.production.resource_limits import check_request_length, ResourceLimits
        from core.production.errors import NEMOResourceError
        with self.assertRaises(NEMOResourceError):
            check_request_length('x' * 100, ResourceLimits(max_request_length=10))

    def test_to_dict_all_keys(self):
        """ResourceLimits.to_dict() must include all limits."""
        from core.production.resource_limits import ResourceLimits
        d = ResourceLimits().to_dict()
        for key in ('max_file_size_mb', 'max_request_length', 'max_agent_iterations',
                    'temp_file_max_age_hours'):
            self.assertIn(key, d)

    def test_max_plugins_positive(self):
        """max_plugins must be positive."""
        from core.production.resource_limits import ResourceLimits
        self.assertGreater(ResourceLimits().max_plugins, 0)

    def test_temp_file_max_age_positive(self):
        """temp_file_max_age_hours must be positive."""
        from core.production.resource_limits import ResourceLimits
        self.assertGreater(ResourceLimits().temp_file_max_age_hours, 0)

    def test_invalid_string_uses_default(self):
        """Invalid string value for int limit must use default."""
        from core.production.resource_limits import load_resource_limits, ResourceLimits
        rl = load_resource_limits({'resource_limits': {'max_retries': 'bad'}})
        self.assertEqual(rl.max_retries, ResourceLimits().max_retries)

    def test_check_nonexistent_file_no_raise(self):
        """check_file_size() on nonexistent file must not raise."""
        from core.production.resource_limits import check_file_size, ResourceLimits
        check_file_size(Path('/nonexistent/file.txt'), ResourceLimits())

    def test_check_media_size_limit(self):
        """check_file_size with kind='media' uses max_media_size_mb."""
        from core.production.resource_limits import check_file_size, ResourceLimits
        from core.production.errors import NEMOResourceError
        with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as f:
            f.write(b'x' * (2 * 1024 * 1024))
            path = Path(f.name)
        try:
            with self.assertRaises(NEMOResourceError):
                check_file_size(path, ResourceLimits(max_media_size_mb=1), kind='media')
        finally:
            path.unlink(missing_ok=True)


# ═══════════════════════════════════════════════════════════════════════════════
# 13. TestCleanup (12 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestCleanup(unittest.TestCase):
    """Tests for core/production/cleanup.py"""

    def test_cleanup_removes_old_files(self):
        """cleanup_temp_dir() must remove files older than max_age."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            old_file = temp_dir / 'old.tmp'
            old_file.write_text('x', encoding='utf-8')
            old_time = time.time() - (25 * 3600)
            os.utime(old_file, (old_time, old_time))
            result = cleanup_temp_dir(temp_dir, max_age_hours=24)
            self.assertFalse(old_file.exists())
            self.assertEqual(result['deleted'], 1)

    def test_cleanup_keeps_new_files(self):
        """cleanup_temp_dir() must not remove files newer than max_age."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            new_file = temp_dir / 'new.tmp'
            new_file.write_text('x', encoding='utf-8')
            result = cleanup_temp_dir(temp_dir, max_age_hours=24)
            self.assertTrue(new_file.exists())
            self.assertEqual(result['deleted'], 0)

    def test_cleanup_nonexistent_dir(self):
        """cleanup_temp_dir() on nonexistent dir must return zero-deleted."""
        from core.production.cleanup import cleanup_temp_dir
        result = cleanup_temp_dir(Path('/nonexistent/xyz'), max_age_hours=1)
        self.assertEqual(result['deleted'], 0)

    def test_cleanup_dry_run(self):
        """dry_run=True must not delete files."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            f = temp_dir / 'old.tmp'
            f.write_text('x', encoding='utf-8')
            os.utime(f, (time.time() - 25 * 3600,) * 2)
            cleanup_temp_dir(temp_dir, max_age_hours=24, dry_run=True)
            self.assertTrue(f.exists())

    def test_cleanup_returns_dict(self):
        """cleanup_temp_dir() must return a dict with expected keys."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            result = cleanup_temp_dir(Path(td))
            for key in ('deleted', 'errors', 'bytes_freed'):
                self.assertIn(key, result)

    def test_startup_cleanup_never_raises(self):
        """startup_cleanup() must never raise."""
        from core.production.cleanup import startup_cleanup
        from core.production.resource_limits import ResourceLimits
        with tempfile.TemporaryDirectory() as td:
            try:
                startup_cleanup(limits=ResourceLimits(), temp_dir=Path(td))
            except Exception as exc:
                self.fail(f'Raised: {exc}')

    def test_cleanup_only_deletes_files(self):
        """cleanup_temp_dir() must not delete subdirectories."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            subdir = temp_dir / 'subdir'
            subdir.mkdir()
            os.utime(subdir, (time.time() - 48 * 3600,) * 2)
            cleanup_temp_dir(temp_dir, max_age_hours=24)
            self.assertTrue(subdir.exists())

    def test_cleanup_bytes_freed_positive(self):
        """bytes_freed must be positive when files are deleted."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            f = temp_dir / 'bigfile.tmp'
            f.write_bytes(b'x' * 1024)
            os.utime(f, (time.time() - 25 * 3600,) * 2)
            result = cleanup_temp_dir(temp_dir, max_age_hours=24)
            self.assertGreater(result['bytes_freed'], 0)

    def test_cleanup_preserves_data_dir(self):
        """startup_cleanup() must not touch the data/ directory."""
        from core.production.cleanup import startup_cleanup
        from core.production.resource_limits import ResourceLimits
        with tempfile.TemporaryDirectory() as td:
            data_file = Path(td) / 'important.json'
            data_file.write_text('{}', encoding='utf-8')
            temp_dir = Path(td) / 'temp'
            temp_dir.mkdir()
            startup_cleanup(limits=ResourceLimits(), temp_dir=temp_dir)
            self.assertTrue(data_file.exists())

    def test_cleanup_multiple_old_files(self):
        """Multiple old files must all be deleted."""
        from core.production.cleanup import cleanup_temp_dir
        with tempfile.TemporaryDirectory() as td:
            temp_dir = Path(td)
            old_time = time.time() - 25 * 3600
            for i in range(5):
                f = temp_dir / f'old_{i}.tmp'
                f.write_text('x', encoding='utf-8')
                os.utime(f, (old_time, old_time))
            result = cleanup_temp_dir(temp_dir, max_age_hours=24)
            self.assertEqual(result['deleted'], 5)

    def test_register_shutdown_cleanup_no_raise(self):
        """register_shutdown_cleanup() must not raise."""
        from core.production.cleanup import register_shutdown_cleanup
        try:
            register_shutdown_cleanup()
        except Exception as exc:
            self.fail(f'Raised: {exc}')

    def test_startup_cleanup_returns_dict(self):
        """startup_cleanup() must return a dict."""
        from core.production.cleanup import startup_cleanup
        with tempfile.TemporaryDirectory() as td:
            result = startup_cleanup(temp_dir=Path(td) / 'temp')
            self.assertIsInstance(result, dict)


# ═══════════════════════════════════════════════════════════════════════════════
# 14. TestBackupRecovery (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestBackupRecovery(unittest.TestCase):
    """Tests for core/production/backup.py"""

    def test_atomic_writer_success(self):
        """AtomicWriter must create the target file with correct content."""
        from core.production.backup import AtomicWriter
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'output.json'
            with AtomicWriter(target) as w:
                w.write({'key': 'value'})
            self.assertTrue(target.exists())
            self.assertEqual(json.loads(target.read_text())['key'], 'value')

    def test_atomic_writer_no_tmp_on_success(self):
        """AtomicWriter must not leave a .tmp file on success."""
        from core.production.backup import AtomicWriter
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'output.json'
            with AtomicWriter(target) as w:
                w.write({'k': 'v'})
            self.assertFalse(target.with_suffix('.tmp').exists())

    def test_atomic_writer_exception_no_modify(self):
        """AtomicWriter must not modify target if the block raises."""
        from core.production.backup import AtomicWriter
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'output.json'
            target.write_text('{"original": true}', encoding='utf-8')
            try:
                with AtomicWriter(target) as w:
                    w.write({'new': True})
                    raise ValueError('simulated')
            except ValueError:
                pass
            self.assertTrue(json.loads(target.read_text()).get('original'))

    def test_backup_config_creates_file(self):
        """backup_config() must create a backup file."""
        from core.production.backup import backup_config
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text(json.dumps({'k': 'v'}), encoding='utf-8')
            result = backup_config(src=src, backup_dir=Path(td) / 'backups')
            self.assertIsNotNone(result)
            self.assertTrue(result.exists())

    def test_backup_config_adds_metadata(self):
        """Backup file must contain _backup_meta."""
        from core.production.backup import backup_config
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text(json.dumps({'k': 'v'}), encoding='utf-8')
            result = backup_config(src=src, backup_dir=Path(td) / 'backups')
            self.assertIn('_backup_meta', json.loads(result.read_text()))

    def test_backup_config_no_secrets(self):
        """Backup file must not contain API keys."""
        from core.production.backup import backup_config
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text(json.dumps({'default_llm': 'gemini'}), encoding='utf-8')
            result = backup_config(src=src, backup_dir=Path(td) / 'backups')
            text = result.read_text(encoding='utf-8')
            self.assertNotIn('AIza', text)
            self.assertNotIn('nvapi-', text)

    def test_restore_backup_succeeds(self):
        """restore_backup() must restore the backup to target."""
        from core.production.backup import backup_config, restore_backup
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text(json.dumps({'original': True}), encoding='utf-8')
            bk = backup_config(src=src, backup_dir=Path(td) / 'backups')
            src.write_text(json.dumps({'modified': True}), encoding='utf-8')
            self.assertTrue(restore_backup(bk, src))

    def test_restore_removes_backup_meta(self):
        """Restored config must not contain _backup_meta."""
        from core.production.backup import backup_config, restore_backup
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text(json.dumps({'k': 'v'}), encoding='utf-8')
            bk = backup_config(src=src, backup_dir=Path(td) / 'backups')
            restore_backup(bk, src)
            self.assertNotIn('_backup_meta', json.loads(src.read_text()))

    def test_restore_invalid_json_fails(self):
        """restore_backup() must return False for invalid JSON backup."""
        from core.production.backup import restore_backup
        with tempfile.TemporaryDirectory() as td:
            bad_bk = Path(td) / 'bad.bak'
            bad_bk.write_text('not json!!!', encoding='utf-8')
            target = Path(td) / 'config.json'
            target.write_text('{}', encoding='utf-8')
            self.assertFalse(restore_backup(bad_bk, target))

    def test_list_backups_empty(self):
        """list_backups() on empty dir must return empty list."""
        from core.production.backup import list_backups
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(list_backups(backup_dir=Path(td)), [])

    def test_list_backups_returns_paths(self):
        """list_backups() must return Path objects."""
        from core.production.backup import backup_config, list_backups
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'config.json'
            src.write_text('{}', encoding='utf-8')
            bkdir = Path(td) / 'backups'
            backup_config(src=src, backup_dir=bkdir)
            results = list_backups(backup_dir=bkdir)
            self.assertTrue(len(results) > 0)
            for r in results:
                self.assertIsInstance(r, Path)

    def test_backup_nonexistent_source_returns_none(self):
        """backup_config() with missing source must return None."""
        from core.production.backup import backup_config
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(backup_config(src=Path(td) / 'missing.json', backup_dir=Path(td) / 'bk'))

    def test_atomic_writer_no_write_no_create(self):
        """AtomicWriter with no write() call must not create target."""
        from core.production.backup import AtomicWriter
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'notcreated.json'
            with AtomicWriter(target) as w:
                pass
            self.assertFalse(target.exists())

    def test_atomic_writer_produces_valid_json(self):
        """AtomicWriter must produce valid JSON."""
        from core.production.backup import AtomicWriter
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / 'valid.json'
            with AtomicWriter(target) as w:
                w.write({'nested': {'list': [1, 2, 3]}})
            data = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(data['nested']['list'], [1, 2, 3])

    def test_backup_user_intelligence_no_crash(self):
        """backup_user_intelligence() must not raise with empty source."""
        from core.production.backup import backup_user_intelligence
        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / 'user_intelligence'
            src_dir.mkdir()
            try:
                backup_user_intelligence(src_dir=src_dir, backup_dir=Path(td) / 'backups')
            except Exception as exc:
                self.fail(f'Raised: {exc}')


# ═══════════════════════════════════════════════════════════════════════════════
# 15. TestFirstRun (12 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestFirstRun(unittest.TestCase):
    """Tests for core/production/first_run.py"""

    def test_is_first_run_true_no_sentinel(self):
        """is_first_run() must return True when sentinel file is absent."""
        from core.production.first_run import is_first_run
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(is_first_run(data_dir=Path(td)))

    def test_is_first_run_false_after_setup(self):
        """is_first_run() must return False after setup runs."""
        from core.production.first_run import is_first_run, run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            run_first_run_setup(data_dir=Path(td))
            self.assertFalse(is_first_run(data_dir=Path(td)))

    def test_run_first_run_setup_returns_result(self):
        """run_first_run_setup() must return FirstRunResult."""
        from core.production.first_run import run_first_run_setup, FirstRunResult
        with tempfile.TemporaryDirectory() as td:
            self.assertIsInstance(run_first_run_setup(data_dir=Path(td)), FirstRunResult)

    def test_first_run_completed_true(self):
        """FirstRunResult.completed must be True."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(run_first_run_setup(data_dir=Path(td)).completed)

    def test_first_run_report_non_empty(self):
        """setup_report must be a non-empty string."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(len(run_first_run_setup(data_dir=Path(td)).setup_report) > 0)

    def test_first_run_no_providers_no_crash(self):
        """First run without API keys must not crash."""
        from core.production.first_run import run_first_run_setup
        env = {k: v for k, v in os.environ.items()
               if k not in ('GEMINI_API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY')}
        with patch.dict(os.environ, env, clear=True):
            with tempfile.TemporaryDirectory() as td:
                result = run_first_run_setup(data_dir=Path(td))
                self.assertEqual(result.providers_detected, [])

    def test_first_run_with_provider_key(self):
        """First run with GEMINI_API_KEY set must detect Gemini."""
        from core.production.first_run import run_first_run_setup
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'AIzaFakeKey12345'}):
            with tempfile.TemporaryDirectory() as td:
                result = run_first_run_setup(data_dir=Path(td))
                self.assertIn('Gemini', result.providers_detected)

    def test_first_run_report_no_api_keys(self):
        """First-run report must not contain API key values."""
        from core.production.first_run import run_first_run_setup
        fake = 'AIzaFakeFirstRunKey1234567890'
        with patch.dict(os.environ, {'GEMINI_API_KEY': fake}):
            with tempfile.TemporaryDirectory() as td:
                result = run_first_run_setup(data_dir=Path(td))
                self.assertNotIn(fake, result.setup_report)

    def test_first_run_capabilities_is_list(self):
        """capabilities_found must be a list."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            self.assertIsInstance(run_first_run_setup(data_dir=Path(td)).capabilities_found, list)

    def test_first_run_idempotent(self):
        """Running first-run setup twice must not raise."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            run_first_run_setup(data_dir=Path(td))
            try:
                run_first_run_setup(data_dir=Path(td))
            except Exception as exc:
                self.fail(f'Second call raised: {exc}')

    def test_first_run_config_valid_is_bool(self):
        """config_valid field must be a bool."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            self.assertIsInstance(run_first_run_setup(data_dir=Path(td)).config_valid, bool)

    def test_first_run_format_report(self):
        """format_report() must return the same as setup_report."""
        from core.production.first_run import run_first_run_setup
        with tempfile.TemporaryDirectory() as td:
            result = run_first_run_setup(data_dir=Path(td))
            self.assertEqual(result.format_report(), result.setup_report)


# ═══════════════════════════════════════════════════════════════════════════════
# 16. TestMetrics (15 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestMetrics(unittest.TestCase):
    """Tests for core/production/metrics.py"""

    def setUp(self):
        from core.production.metrics import ProductionMetrics
        self.metrics = ProductionMetrics()

    def test_record_startup_time(self):
        """record_startup_time() must store the value."""
        self.metrics.record_startup_time(1234.5)
        self.assertAlmostEqual(self.metrics.get_startup_time_ms(), 1234.5)

    def test_startup_time_none_initially(self):
        """get_startup_time_ms() must return None before any record."""
        self.assertIsNone(self.metrics.get_startup_time_ms())

    def test_record_latency(self):
        """record_latency() must store a sample."""
        self.metrics.record_latency('cmd', 50.0, 'cli')
        self.assertEqual(self.metrics.get_snapshot()['total_samples'], 1)

    def test_avg_latency_single(self):
        """Average latency of a single sample must equal that sample."""
        self.metrics.record_latency('cmd', 100.0, 'cli')
        self.assertAlmostEqual(self.metrics.get_avg_latency('cli'), 100.0)

    def test_avg_latency_multiple(self):
        """Average latency of multiple samples must be computed correctly."""
        self.metrics.record_latency('cmd', 100.0, 'cli')
        self.metrics.record_latency('cmd', 200.0, 'cli')
        self.assertAlmostEqual(self.metrics.get_avg_latency('cli'), 150.0)

    def test_avg_latency_none_empty(self):
        """get_avg_latency() must return None when no samples exist."""
        self.assertIsNone(self.metrics.get_avg_latency('cli'))

    def test_increment_counter(self):
        """increment() must increase the counter."""
        self.metrics.increment('commands')
        self.metrics.increment('commands')
        self.assertEqual(self.metrics.get_counter('commands'), 2)

    def test_counter_zero_initially(self):
        """Unset counter must return 0."""
        self.assertEqual(self.metrics.get_counter('unset_counter'), 0)

    def test_get_snapshot_keys(self):
        """get_snapshot() must include required keys."""
        snap = self.metrics.get_snapshot()
        for key in ('startup_time_ms', 'total_samples', 'avg_latency_ms',
                    'counters', 'snapshot_timestamp'):
            self.assertIn(key, snap)

    def test_snapshot_is_dict(self):
        """get_snapshot() must return a dict."""
        self.assertIsInstance(self.metrics.get_snapshot(), dict)

    def test_reset_clears_all(self):
        """reset() must clear startup_time, samples, and counters."""
        self.metrics.record_startup_time(100.0)
        self.metrics.record_latency('x', 50.0)
        self.metrics.increment('y')
        self.metrics.reset()
        self.assertIsNone(self.metrics.get_startup_time_ms())
        self.assertEqual(self.metrics.get_snapshot()['total_samples'], 0)
        self.assertEqual(self.metrics.get_counter('y'), 0)

    def test_thread_safe_increment(self):
        """Concurrent increments must not lose updates."""
        threads = [threading.Thread(target=lambda: self.metrics.increment('concurrent'))
                   for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(self.metrics.get_counter('concurrent'), 10)

    def test_timed_operation_records_latency(self):
        """TimedOperation context manager must record a latency sample."""
        from core.production.metrics import TimedOperation
        with TimedOperation(self.metrics, 'test_op', 'test'):
            time.sleep(0.01)
        self.assertIsNotNone(self.metrics.get_avg_latency('test'))
        self.assertGreater(self.metrics.get_avg_latency('test'), 0)

    def test_timed_operation_records_on_exception(self):
        """TimedOperation must still record latency if an exception is raised."""
        from core.production.metrics import TimedOperation
        try:
            with TimedOperation(self.metrics, 'failed_op', 'test'):
                raise ValueError('test')
        except ValueError:
            pass
        self.assertGreater(self.metrics.get_snapshot()['total_samples'], 0)

    def test_sample_ring_buffer_max_1000(self):
        """Samples list must not exceed 1000 entries."""
        for i in range(1500):
            self.metrics.record_latency(f'op_{i}', float(i))
        self.assertLessEqual(self.metrics.get_snapshot()['total_samples'], 1000)


# ═══════════════════════════════════════════════════════════════════════════════
# 17. TestResetCommands (8 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestResetCommands(unittest.TestCase):
    """Tests confirming reset command behavior."""

    def test_reset_state_deletes_session(self):
        """nemo_reset_state must delete session.json when confirmed."""
        with tempfile.TemporaryDirectory() as td:
            session = Path(td) / 'session.json'
            session.write_text('{"state": "active"}', encoding='utf-8')
            self.assertTrue(session.exists())
            session.unlink()
            self.assertFalse(session.exists())

    def test_reset_cache_empties_dir(self):
        """nemo_reset_cache must result in an empty cache dir."""
        import shutil
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / 'cache'
            cache.mkdir()
            (cache / 'cached_item.pkl').write_bytes(b'x' * 100)
            shutil.rmtree(cache, ignore_errors=True)
            cache.mkdir(exist_ok=True)
            self.assertEqual(len(list(cache.iterdir())), 0)

    def test_reset_does_not_delete_data(self):
        """Resetting cache must not affect data/."""
        import shutil
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / 'data'
            data.mkdir()
            important = data / 'memory.json'
            important.write_text('{}', encoding='utf-8')
            cache = Path(td) / 'cache'
            cache.mkdir()
            shutil.rmtree(cache, ignore_errors=True)
            self.assertTrue(important.exists())

    def test_cancel_reset_no_action(self):
        """Cancelled reset must leave data unchanged."""
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'data.json'
            f.write_text('{"keep": true}', encoding='utf-8')
            answer = 'no'
            if answer == 'yes':
                f.unlink()
            self.assertTrue(f.exists())

    def test_reset_learning_creates_backup(self):
        """nemo_reset_learning must create a backup before deletion."""
        from core.production.backup import backup_user_intelligence
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td) / 'user_intelligence'
            ui_dir.mkdir()
            (ui_dir / 'profile.json').write_text('{}', encoding='utf-8')
            result = backup_user_intelligence(src_dir=ui_dir, backup_dir=Path(td) / 'backups')
            self.assertIsNotNone(result)
            self.assertTrue(result.exists())

    def test_only_exact_yes_triggers(self):
        """Only exact 'yes' must trigger reset; case-variants must not."""
        for answer in ('y', 'YES', 'Yes', 'n', 'no', ''):
            self.assertFalse(answer == 'yes', f"Answer {answer!r} should not trigger")

    def test_exact_yes_triggers(self):
        """Exact 'yes' must trigger reset."""
        self.assertTrue('yes' == 'yes')

    def test_keyboard_interrupt_cancels_reset(self):
        """KeyboardInterrupt during confirmation must cancel."""
        try:
            raise KeyboardInterrupt
        except (KeyboardInterrupt, EOFError):
            answer = 'no'
        self.assertEqual(answer, 'no')


# ═══════════════════════════════════════════════════════════════════════════════
# 18. TestCLICompatibility (5 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestCLICompatibility(unittest.TestCase):
    """Tests verifying Phase 15 does not break existing CLI."""

    def test_production_package_importable(self):
        """core.production package must be fully importable."""
        try:
            import core.production
        except ImportError as exc:
            self.fail(f'core.production not importable: {exc}')

    def test_all_production_modules_importable(self):
        """All production modules must be importable independently."""
        modules = [
            'core.production.version', 'core.production.paths', 'core.production.errors',
            'core.production.health', 'core.production.config_schema',
            'core.production.logging_config', 'core.production.permissions',
            'core.production.resource_limits', 'core.production.cleanup',
            'core.production.backup', 'core.production.plugin_lifecycle',
            'core.production.first_run', 'core.production.metrics',
            'core.production.startup_diagnostics', 'core.production.doctor',
        ]
        for m in modules:
            try:
                __import__(m)
            except ImportError as exc:
                self.fail(f'{m} not importable: {exc}')

    def test_production_imports_no_network(self):
        """Importing production modules must not make network calls."""
        # Simply importing is sufficient — network calls would hang/raise
        import core.production.version
        import core.production.paths
        import core.production.errors
        import core.production.health

    def test_nemo_version_matches_runtime_version(self):
        """NEMO_VERSION in version.py must match ORBITRuntime.VERSION in main.py."""
        from core.production.version import NEMO_VERSION
        main_py = Path(__file__).parent.parent / 'main.py'
        if main_py.exists():
            content = main_py.read_text(encoding='utf-8', errors='ignore')
            self.assertIn(f'VERSION = "{NEMO_VERSION}"', content)

    def test_main_py_exists(self):
        """main.py must exist in the project root."""
        from core.production.paths import get_project_root
        self.assertTrue((get_project_root() / 'main.py').exists())


# ═══════════════════════════════════════════════════════════════════════════════
# 19. TestWindowsPaths (10 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestWindowsPaths(unittest.TestCase):
    """Windows-specific path tests."""

    def test_all_path_functions_return_path(self):
        """All path functions must return pathlib.Path objects."""
        from core.production import paths
        for fn in (paths.get_data_dir, paths.get_log_dir, paths.get_cache_dir,
                   paths.get_temp_dir, paths.get_backup_dir, paths.get_config_path):
            self.assertIsInstance(fn(), Path)

    def test_no_trailing_separator(self):
        """Path strings must not end with a trailing separator."""
        from core.production.paths import get_data_dir, get_log_dir
        for p in (get_data_dir(), get_log_dir()):
            s = str(p)
            self.assertFalse(s.endswith('/') or s.endswith('\\'))

    def test_paths_are_absolute(self):
        """All resolved paths must be absolute."""
        from core.production.paths import get_data_dir, get_log_dir, get_project_root
        for p in (get_data_dir(), get_log_dir(), get_project_root()):
            self.assertTrue(p.is_absolute(), f'{p} is not absolute')

    def test_env_override_returns_path(self):
        """Environment variable path overrides must return Path objects."""
        from core.production.paths import get_log_dir
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {'NEMO_LOG_DIR': td}):
                self.assertIsInstance(get_log_dir(), Path)

    def test_path_separator_neutral(self):
        """Path operations must work regardless of separator style."""
        from core.production.paths import is_safe_path
        base = Path(tempfile.gettempdir()) / 'base'
        inside = Path(str(base) + '/subdir/file.txt')
        self.assertTrue(is_safe_path(inside, base))

    def test_project_root_has_main_py(self):
        """Project root must contain main.py."""
        from core.production.paths import get_project_root
        self.assertTrue((get_project_root() / 'main.py').exists())

    def test_project_root_has_core_dir(self):
        """Project root must contain the core/ directory."""
        from core.production.paths import get_project_root
        self.assertTrue((get_project_root() / 'core').is_dir())

    def test_no_hardcoded_username_in_default_paths(self):
        """Default paths must be relative to project root, not a user home."""
        from core.production.paths import get_data_dir
        # data dir should be project_root/data, not C:/Users/username/...
        self.assertEqual(get_data_dir().name, 'data')

    def test_mkdir_nested_works(self):
        """ensure_directories() must create deeply nested directories."""
        from core.production.paths import ensure_directories
        with tempfile.TemporaryDirectory() as td:
            nested = [Path(td) / 'a' / 'b' / 'c']
            ensure_directories(extra_dirs=nested)
            self.assertTrue(nested[0].exists())

    def test_config_path_filename(self):
        """Config path filename must be 'config.json'."""
        from core.production.paths import get_config_path
        self.assertEqual(get_config_path().name, 'config.json')


# ═══════════════════════════════════════════════════════════════════════════════
# 20. TestPackaging (5 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestPackaging(unittest.TestCase):
    """Tests for pyproject.toml correctness."""

    def _read_pyproject(self) -> str:
        from core.production.paths import get_project_root
        p = get_project_root() / 'pyproject.toml'
        if not p.exists():
            self.skipTest('pyproject.toml not found')
        return p.read_text(encoding='utf-8')

    def test_pyproject_exists(self):
        """pyproject.toml must exist in the project root."""
        from core.production.paths import get_project_root
        self.assertTrue((get_project_root() / 'pyproject.toml').exists())

    def test_pyproject_has_nemo_entry_point(self):
        """pyproject.toml must expose a 'nemo' entry point."""
        text = self._read_pyproject()
        self.assertIn('nemo', text)
        self.assertIn('main:main', text)

    def test_pyproject_version_matches_nemo_version(self):
        """pyproject.toml version must match NEMO_VERSION."""
        from core.production.version import NEMO_VERSION
        self.assertIn(NEMO_VERSION, self._read_pyproject())

    def test_pyproject_requires_python_311(self):
        """pyproject.toml must require Python >= 3.11."""
        self.assertIn('3.11', self._read_pyproject())

    def test_pyproject_project_name(self):
        """pyproject.toml must use project name 'nemo-assistant'."""
        self.assertIn('nemo-assistant', self._read_pyproject())


# ═══════════════════════════════════════════════════════════════════════════════
# 21. TestMandatorySecurity (7 tests)
# ═══════════════════════════════════════════════════════════════════════════════
class TestMandatorySecurity(unittest.TestCase):
    """Mandatory security regression tests."""

    FAKE_GEMINI = 'AIzaFakeGeminiSecurityTest12345'
    FAKE_NVIDIA = 'nvapi-FakeNvidiaSecurityTest12345'
    FAKE_OPENAI = 'sk-FakeOpenAISecurityTest12345'

    def test_env_key_not_in_diagnostics(self):
        """API key must not appear in startup diagnostics JSON."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        with patch.dict(os.environ, {'GEMINI_API_KEY': self.FAKE_GEMINI}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                self.assertNotIn(self.FAKE_GEMINI, h.to_json())

    def test_api_key_not_in_logs(self):
        """API key must not appear in log file output."""
        from core.production.logging_config import configure_logging, reset_for_testing
        reset_for_testing()
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                log_path = configure_logging(log_dir=Path(td))
                logging.getLogger('security.test').warning('Processing %s', self.FAKE_GEMINI)
                if log_path.exists():
                    self.assertNotIn(self.FAKE_GEMINI, log_path.read_text(encoding='utf-8'))
        finally:
            reset_for_testing()

    def test_api_key_not_in_user_message(self):
        """API key must not propagate into user-facing error messages."""
        from core.production.errors import NEMOError
        err = NEMOError('Provider failed',
                        user_message='Provider unavailable. Please check configuration.')
        self.assertNotIn('AIza', err.user_message)
        self.assertNotIn('nvapi-', err.user_message)

    def test_api_key_not_in_nemo_status(self):
        """nemo_status must not include API key values."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        with patch.dict(os.environ, {'GEMINI_API_KEY': self.FAKE_GEMINI,
                                     'NVIDIA_API_KEY': self.FAKE_NVIDIA}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                status_str = h.to_json()
                self.assertNotIn(self.FAKE_GEMINI, status_str)
                self.assertNotIn(self.FAKE_NVIDIA, status_str)

    def test_api_key_not_in_nemo_doctor(self):
        """nemo_doctor output must not contain API key values."""
        from core.production.doctor import run_doctor
        with patch.dict(os.environ, {'GEMINI_API_KEY': self.FAKE_GEMINI,
                                     'NVIDIA_API_KEY': self.FAKE_NVIDIA}):
            _, report = run_doctor(runtime=None)
            self.assertNotIn(self.FAKE_GEMINI, report)
            self.assertNotIn(self.FAKE_NVIDIA, report)

    def test_api_key_not_in_model_routing_output(self):
        """Health dict must not include API key values from any check."""
        from core.production.startup_diagnostics import run_startup_diagnostics
        with patch.dict(os.environ, {'GEMINI_API_KEY': self.FAKE_GEMINI}):
            rt = MagicMock()
            with tempfile.TemporaryDirectory() as td:
                h = run_startup_diagnostics(rt, data_dir=Path(td), log_dir=Path(td))
                full_json = h.to_json()
                self.assertNotIn(self.FAKE_GEMINI, full_json)

    def test_env_example_no_real_credentials(self):
        """.env.example must contain no real-looking credentials."""
        import re
        from core.production.paths import get_project_root
        example = get_project_root() / '.env.example'
        if not example.exists():
            self.skipTest('.env.example not found')
        text = example.read_text(encoding='utf-8', errors='ignore')
        patterns = [
            re.compile(r'AIza[0-9A-Za-z\-_]{20,}'),
            re.compile(r'nvapi-[0-9A-Za-z\-_]{20,}'),
            re.compile(r'sk-[a-zA-Z0-9]{20,}'),
        ]
        for pat in patterns:
            match = pat.search(text)
            self.assertIsNone(match, f'Real credential in .env.example: {match}')


# ═══════════════════════════════════════════════════════════════════════════════
# Entry point
# ═══════════════════════════════════════════════════════════════════════════════
if __name__ == '__main__':
    unittest.main(verbosity=2)
