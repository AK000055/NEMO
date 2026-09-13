"""
tests/test_phase21b1_hygiene.py
================================
NEMO Phase 21B.1 — Regression Hygiene & Activity-Inference Semantic Hardening

Tests covering:
  1. Unknown application behavior — Phase 20 contract
  2. README branding — current public version
  3. ActivityType is an inference, not a certainty
  4. Evidence remains separately represented
  5. ".py" evidence supports CODING without making a language claim
  6. Confidence always <= MAX_CONFIDENCE (0.95)
  7. Privacy/security invariants (regression)
  8. Spotify hijack / hysteresis regression
  9. Registry isolation — dynamically registered test apps must not leak
"""
from __future__ import annotations

import ast
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).parent.parent


# =============================================================================
# 1 — Unknown application contract (Phase 20)
# =============================================================================

class TestUnknownApplicationContract:
    """Phase 20 contract: find(..., auto_register_unknown=False) returns None
    for an app name that is not registered and does not fuzzy-match anything
    in the registry.
    """

    def setup_method(self):
        from core.application_discovery import APP_DISCOVERY
        APP_DISCOVERY.startup_sync()

    def test_find_with_auto_false_returns_none_for_gibberish(self):
        """A clearly-invented name must return None when auto-register is off."""
        from core.application_agent.registry import CAPABILITY_REGISTRY
        result = CAPABILITY_REGISTRY.find(
            "zzz_xyzzy_not_installed_12345",
            auto_register_unknown=False,
        )
        assert result is None, (
            f"Expected None for unknown app, got {result!r}. "
            "Registry may be contaminated by a previous test."
        )

    def test_find_with_auto_false_returns_none_for_fake_app(self):
        """A second invented name must also return None."""
        from core.application_agent.registry import CAPABILITY_REGISTRY
        result = CAPABILITY_REGISTRY.find(
            "xyzFakeApp_notReal",
            auto_register_unknown=False,
        )
        assert result is None, (
            f"Expected None, got {result!r}. "
            "Check that no test registered fake_app_zz without cleanup."
        )

    def test_resolve_unknown_app_returns_none(self):
        """CAPABILITY_REGISTRY must return None for an unknown app when auto_register=False."""
        from core.application_agent.registry import CAPABILITY_REGISTRY
        result = CAPABILITY_REGISTRY.find(
            "xyzFakeApp9999_notReallyInstalled",
            auto_register_unknown=False,
        )
        assert result is None

    def test_notepad_still_resolves(self):
        from core.application_discovery import APP_DISCOVERY
        APP_DISCOVERY.startup_sync()
        from core.application_agent.registry import CAPABILITY_REGISTRY
        result = CAPABILITY_REGISTRY.find("notepad", auto_register_unknown=False)
        assert result is not None

    def test_registered_then_unregistered_returns_none(self):
        from core.application_agent.registry import CAPABILITY_REGISTRY
        CAPABILITY_REGISTRY.register_discovered_app(
            application_id="__test_hygiene_app__",
            display_name="Test Hygiene App",
        )
        assert CAPABILITY_REGISTRY.find("__test_hygiene_app__") is not None
        removed = CAPABILITY_REGISTRY.unregister("__test_hygiene_app__")
        assert removed is True
        result = CAPABILITY_REGISTRY.find(
            "__test_hygiene_app__",
            auto_register_unknown=False,
        )
        assert result is None


# =============================================================================
# 2 — README branding
# =============================================================================

class TestReadmeBranding:
    """README must contain NEMO branding and the current public version (2.0.0)."""

    def test_readme_exists(self):
        assert (_ROOT / "README.md").exists(), "README.md not found"

    def test_readme_contains_nemo(self):
        content = (_ROOT / "README.md").read_text(encoding="utf-8", errors="ignore")
        assert "NEMO" in content

    def test_readme_contains_current_version(self):
        content = (_ROOT / "README.md").read_text(encoding="utf-8", errors="ignore")
        assert "2.0.0" in content, (
            "README.md does not mention 2.0.0. "
            "Update this test and README together when the version changes."
        )

    def test_readme_no_old_version_banner(self):
        content = (_ROOT / "README.md").read_text(encoding="utf-8", errors="ignore")
        bad_lines = [l for l in content.splitlines() if "1.7.0" in l and "Version" in l]
        assert not bad_lines, f"README still has a 1.7.0 version banner: {bad_lines[:1]}"


# =============================================================================
# 3 — ActivityType is an inference, not a certainty
# =============================================================================

class TestActivityInferenceSemantics:

    def test_hypothesis_docstring_uses_inference_language(self):
        from core.presence.activity_models import ActivityHypothesis
        doc = (ActivityHypothesis.__doc__ or "").lower()
        assert any(w in doc for w in ("probable", "inferred", "probabilistic", "likely")), (
            "ActivityHypothesis docstring must use probabilistic language."
        )
        for bad in ("is certain", "guarantees", "proves", "ground truth"):
            assert bad not in doc, f"Docstring uses certainty language: {bad!r}"

    def test_hypothesis_confidence_hard_cap(self):
        # The dataclass clamps to [0, 1.0]; MAX_CONFIDENCE (0.95) is
        # enforced by ActivityUnderstanding.infer(), not the constructor.
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, confidence=1.0)
        assert h.confidence <= 1.0  # dataclass clamp
        from core.presence.activity_understanding import MAX_CONFIDENCE
        assert MAX_CONFIDENCE < 1.0  # system never reaches certainty

    def test_confidence_clamped_above_one(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.BROWSING, confidence=999.0)
        assert h.confidence <= 1.0

    def test_vscode_signal_weights_below_one(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        signals = extract_application_signals("visual studio code")
        coding = [w for t, w, _ in signals if t == ActivityType.CODING]
        assert coding
        assert all(w < 1.0 for w in coding)

    def test_activity_type_separate_from_evidence(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(
            activity_type=ActivityType.CODING,
            confidence=0.70,
            evidence=("Python file likely open", "App: VS Code"),
        )
        assert h.activity_type == ActivityType.CODING
        assert len(h.evidence) == 2


# =============================================================================
# 4 — Evidence is separately represented
# =============================================================================

class TestEvidenceSeparation:

    def test_evidence_is_tuple(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(
            activity_type=ActivityType.CODING,
            confidence=0.6,
            evidence=["signal A", "signal B"],
        )
        assert isinstance(h.evidence, tuple)

    def test_evidence_is_immutable(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, evidence=("signal",))
        with pytest.raises((AttributeError, TypeError)):
            h.evidence = ("other",)  # type: ignore[misc]

    def test_title_signal_returns_string_evidence(self):
        from core.presence.activity_signals import extract_window_title_signals
        signals = extract_window_title_signals("myfile.py — Visual Studio Code")
        assert len(signals) > 0
        _, _, evidence = signals[0]
        assert isinstance(evidence, str) and evidence

    def test_evidence_in_to_dict(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(
            activity_type=ActivityType.RESEARCH,
            confidence=0.5,
            evidence=("Stack Overflow likely in view",),
        )
        d = h.to_dict()
        assert "evidence" in d
        assert isinstance(d["evidence"], list)
        assert d["evidence"][0] == "Stack Overflow likely in view"


# =============================================================================
# 5 — ".py" supports CODING; does not claim programming language
# =============================================================================

class TestPyExtensionSemantics:

    def test_py_extension_produces_coding_signal(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        signals = extract_window_title_signals("main.py — Visual Studio Code")
        types = [t for t, _, _ in signals]
        assert ActivityType.CODING in types

    def test_py_evidence_uses_hedging_language(self):
        from core.presence.activity_signals import extract_window_title_signals
        signals = extract_window_title_signals("script.py — editor")
        py_signals = [(t, w, e) for t, w, e in signals
                      if "py" in e.lower() or "python" in e.lower()]
        assert py_signals, "Expected a Python-related evidence signal"
        for _, _, ev in py_signals:
            assert any(h in ev.lower() for h in ("likely", "inferred", "probable", "open")), (
                f"Evidence {ev!r} lacks hedging language. "
                "Use e.g. 'Python file likely open', not 'Python file active'."
            )

    def test_py_signal_weight_is_partial(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        signals = extract_window_title_signals("foo.py")
        coding = [(t, w, e) for t, w, e in signals if t == ActivityType.CODING]
        assert coding
        for _, weight, _ in coding:
            assert weight < 0.5, f"Signal weight {weight} is too high for a title hint"

    def test_no_programming_language_field(self):
        from core.presence.activity_models import ActivityHypothesis
        assert not hasattr(ActivityHypothesis, "programming_language"), (
            "Phase 21B must not infer programming languages."
        )


# =============================================================================
# 6 — Confidence <= MAX_CONFIDENCE throughout inference
# =============================================================================

class TestConfidenceCap:

    def test_max_confidence_constant_value(self):
        from core.presence.activity_understanding import MAX_CONFIDENCE
        assert MAX_CONFIDENCE == 0.95

    def test_infer_never_exceeds_max_confidence(self):
        from unittest.mock import MagicMock
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.models import PresenceMode, PresenceState, UserActivityState, PrivacyLevel

        state = MagicMock(spec=PresenceState)
        state.active_application = "visual studio code"
        state.active_window_title = "main.py"
        state.mode = PresenceMode.SIMPLE
        state.privacy_level = PrivacyLevel.SAFE
        state.app_duration_s = 600.0
        state.idle_seconds = 0.0
        state.idle_duration_s = 0.0   # engine uses idle_duration_s
        state.user_activity_state = UserActivityState.ACTIVE

        au = ActivityUnderstanding()
        for _ in range(20):
            h = au.infer(state, [], PresenceMode.SIMPLE)
            assert h.confidence <= 0.95, f"Confidence {h.confidence} > 0.95"

    def test_dataclass_clamps_at_one(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, confidence=2.5)
        assert h.confidence <= 1.0


# =============================================================================
# 7 — Privacy / security regression
# =============================================================================

class TestPrivacySecurityRegression:

    def test_blocked_title_no_signals(self):
        from core.presence.activity_signals import extract_window_title_signals
        signals = extract_window_title_signals("main.py — VS Code", is_blocked=True)
        assert signals == []

    def test_screen_cloud_upload_invariant(self):
        from core.presence import SCREEN_DATA_CLOUD_UPLOAD
        assert SCREEN_DATA_CLOUD_UPLOAD is False

    def test_no_subprocess_in_understanding(self):
        src = (_ROOT / "core" / "presence" / "activity_understanding.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "subprocess"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "subprocess"

    def test_no_model_router_in_understanding(self):
        # ModelRouter must not be *imported*. It may appear in doc comments.
        mod_src = (_ROOT / "core" / "presence" / "activity_understanding.py").read_text(encoding="utf-8")
        tree = ast.parse(mod_src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "model_router" not in alias.name.lower(), \
                        "activity_understanding.py must not import ModelRouter"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "model_router" not in mod.lower(), \
                    "activity_understanding.py must not import from model_router"

    def test_hypothesis_has_no_execute(self):
        from core.presence.activity_models import ActivityHypothesis
        for bad in ("execute", "open_application", "run", "launch"):
            assert not hasattr(ActivityHypothesis, bad)

    def test_task_context_has_no_execute(self):
        from core.presence.task_context import TaskContext
        for bad in ("execute", "open_application", "run", "launch"):
            assert not hasattr(TaskContext, bad)


# =============================================================================
# 8 — Spotify hijack / hysteresis regression
# =============================================================================

class TestHysteresisRegression:

    def _state(self, app, title="", idle=0.0, duration=30.0):
        from unittest.mock import MagicMock
        from core.presence.models import PresenceMode, PresenceState, UserActivityState, PrivacyLevel
        s = MagicMock(spec=PresenceState)
        s.active_application = app
        s.active_window_title = title
        s.mode = PresenceMode.SIMPLE
        s.privacy_level = PrivacyLevel.SAFE
        s.app_duration_s = duration
        s.idle_duration_s = idle   # engine uses idle_duration_s
        s.idle_seconds = idle
        s.user_activity_state = UserActivityState.ACTIVE
        return s

    def test_spotify_does_not_hijack_coding(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.models import PresenceMode
        from core.presence.activity_models import ActivityType
        au = ActivityUnderstanding()
        vs = self._state("visual studio code", "main.py", duration=600.0)
        for _ in range(15):
            h = au.infer(vs, [], PresenceMode.SIMPLE)
        assert h.activity_type == ActivityType.CODING
        # Brief Spotify (5s — debounce zone)
        sp = self._state("spotify", duration=5.0)
        h2 = au.infer(sp, [], PresenceMode.SIMPLE)
        assert h2.activity_type == ActivityType.CODING, (
            f"Hysteresis failed: jumped to {h2.activity_type}"
        )

    def test_off_mode_returns_unknown_zero(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.models import PresenceMode
        from core.presence.activity_models import ActivityType
        au = ActivityUnderstanding()
        state = self._state("visual studio code")
        h = au.infer(state, [], PresenceMode.OFF)
        assert h.activity_type == ActivityType.UNKNOWN
        assert h.confidence == 0.0


# =============================================================================
# 9 — Registry isolation
# =============================================================================

class TestRegistryIsolation:

    def test_unregister_prevents_lookup(self):
        from core.application_agent.registry import CAPABILITY_REGISTRY
        CAPABILITY_REGISTRY.register_discovered_app(
            application_id="fake_app_zz",
            display_name="Fake App ZZ",
        )
        assert CAPABILITY_REGISTRY.find("fake_app_zz") is not None
        CAPABILITY_REGISTRY.unregister("fake_app_zz")
        after = CAPABILITY_REGISTRY.find("fake_app_zz", auto_register_unknown=False)
        assert after is None

    def test_unregister_nonexistent_returns_false(self):
        from core.application_agent.registry import CAPABILITY_REGISTRY
        result = CAPABILITY_REGISTRY.unregister("__definitely_not_registered_xyz__")
        assert result is False
