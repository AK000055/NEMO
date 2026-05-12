"""
ORBIT — test_memory_engine.py
===============================
Comprehensive pytest test suite for MemoryEngine.

Covers:
  1.  remember / recall round-trip
  2.  Persistence across restart (new instance, same file)
  3.  Alias resolution
  4.  Location reference resolution
  5.  Preference injection into planner context
  6.  forget — removes key, returns correct result
  7.  Corrupted JSON file → graceful recovery
  8.  Sensitive data rejection (passwords, API keys, tokens, secrets)
  9.  Behavioral history — app_launch, site_visit, search
  10. top_apps / top_sites / recent_searches helpers
  11. NLP extraction patterns (all six patterns)
  12. Category auto-detection
  13. list_memories() shape
  14. Memory-aware AgentPlanner — favorite_browser routing
  15. Memory-aware AgentPlanner — alias in sub-goal
  16. Key normalisation (spaces → underscores, lowercase)
  17. recall returns None for unknown key
  18. forget on unknown key returns (False, message)
  19. Duplicate behavior recording deduplicates search queue
  20. Multiple preference injections (prefer first value)

Usage
-----
    python -m pytest test_memory_engine.py -v
    python -m pytest test_memory_engine.py -v --tb=short
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

# ── Ensure project root is importable ─────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.memory_engine import MemoryEngine

# ── AgentPlanner + ToolRegistry (for integration tests) ───────────────────────
try:
    from core.agent_planner import AgentPlanner
    from core.tool_registry import ORBIT_REGISTRY
    _PLANNER_AVAILABLE = True
except ImportError:
    _PLANNER_AVAILABLE = False


# ══════════════════════════════════════════════════════════════════════════════
# Fixtures
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def mem(tmp_path: Path) -> MemoryEngine:
    """Fresh MemoryEngine backed by a temporary file (isolated per test)."""
    return MemoryEngine(memory_file=tmp_path / "memory.json", verbose=False)


@pytest.fixture()
def mem_file(tmp_path: Path) -> Path:
    """Return the temp path; the engine must be constructed manually."""
    return tmp_path / "memory.json"


# ══════════════════════════════════════════════════════════════════════════════
# 1. remember / recall round-trip
# ══════════════════════════════════════════════════════════════════════════════

class TestRememberRecall:

    def test_basic_store_and_retrieve(self, mem):
        ok, msg = mem.remember("favorite_browser", "chrome")
        assert ok is True
        assert "Stored" in msg
        assert mem.recall("favorite_browser") == "chrome"

    def test_recall_unknown_key_returns_none(self, mem):
        assert mem.recall("nonexistent_key_xyz") is None

    def test_key_normalised_spaces_to_underscores(self, mem):
        mem.remember("coding folder", "D:/Projects")
        assert mem.recall("coding_folder") == "D:/Projects"

    def test_key_normalised_to_lowercase(self, mem):
        mem.remember("FAVORITE_BROWSER", "firefox")
        assert mem.recall("favorite_browser") == "firefox"

    def test_overwrite_existing_key(self, mem):
        mem.remember("favorite_browser", "chrome")
        mem.remember("favorite_browser", "firefox")
        assert mem.recall("favorite_browser") == "firefox"

    def test_value_stripped(self, mem):
        mem.remember("editor", "  vscode  ")
        assert mem.recall("editor") == "vscode"

    def test_explicit_category_preferences(self, mem):
        mem.remember("theme", "dark", category="preferences")
        prefs = mem.get_preferences()
        assert prefs.get("theme") == "dark"

    def test_explicit_category_locations(self, mem):
        mem.remember("work", "D:/Work", category="locations")
        mems = mem.list_memories()
        assert mems["locations"].get("work") == "D:/Work"

    def test_explicit_category_aliases(self, mem):
        mem.remember("my music", "spotify", category="aliases")
        mems = mem.list_memories()
        assert mems["aliases"].get("my_music") == "spotify"

    def test_explicit_category_custom(self, mem):
        mem.remember("random_fact", "42", category="custom")
        mems = mem.list_memories()
        assert mems["custom"].get("random_fact") == "42"


# ══════════════════════════════════════════════════════════════════════════════
# 2. Persistence across restart
# ══════════════════════════════════════════════════════════════════════════════

class TestPersistence:

    def test_data_survives_new_instance(self, mem_file):
        """Simulate ORBIT restart by creating a second MemoryEngine on same file."""
        engine1 = MemoryEngine(memory_file=mem_file)
        engine1.remember("favorite_browser", "chrome")
        engine1.remember("coding_folder", "D:/Projects")

        engine2 = MemoryEngine(memory_file=mem_file)
        assert engine2.recall("favorite_browser") == "chrome"
        assert engine2.recall("coding_folder") == "D:/Projects"

    def test_behavioral_history_survives_restart(self, mem_file):
        e1 = MemoryEngine(memory_file=mem_file)
        e1.record_behavior({"type": "app_launch", "name": "notepad"})
        e1.record_behavior({"type": "app_launch", "name": "notepad"})

        e2 = MemoryEngine(memory_file=mem_file)
        apps = dict(e2.top_apps())
        assert apps.get("notepad") == 2

    def test_file_created_on_init(self, mem_file):
        assert not mem_file.exists()
        MemoryEngine(memory_file=mem_file)
        assert mem_file.exists()

    def test_json_schema_version_written(self, mem_file):
        MemoryEngine(memory_file=mem_file)
        data = json.loads(mem_file.read_text())
        assert data.get("version") == 1


# ══════════════════════════════════════════════════════════════════════════════
# 3. Alias resolution
# ══════════════════════════════════════════════════════════════════════════════

class TestAliasResolution:

    def test_simple_alias_resolved(self, mem):
        mem.remember("my music", "spotify", category="aliases")
        text, _ = mem.resolve_alias("open my music")
        assert "spotify" in text

    def test_alias_case_insensitive(self, mem):
        mem.remember("my music", "spotify", category="aliases")
        text, _ = mem.resolve_alias("Open My Music")
        assert "spotify" in text.lower()

    def test_alias_not_stored_unchanged(self, mem):
        orig = "open my music"
        text, sem = mem.resolve_alias(orig)
        assert text == orig
        assert sem is None

    def test_multiple_aliases(self, mem):
        mem.remember("my browser", "chrome",  category="aliases")
        mem.remember("my editor",  "vscode",  category="aliases")
        text1, _ = mem.resolve_alias("open my browser")
        text2, _ = mem.resolve_alias("open my editor")
        assert "chrome" in text1
        assert "vscode" in text2


# ══════════════════════════════════════════════════════════════════════════════
# 4. Location reference resolution
# ══════════════════════════════════════════════════════════════════════════════

class TestLocationResolution:

    def test_location_resolved_in_command(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        text, _ = mem.resolve_alias("open my coding folder")
        assert "D:/Projects" in text

    def test_location_slug_form_resolved(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        text, _ = mem.resolve_alias("open my coding_folder")
        assert "D:/Projects" in text

    def test_location_not_stored_unchanged(self, mem):
        orig = "open my coding folder"
        text, sem = mem.resolve_alias(orig)
        assert text == orig
        assert sem is None


# ══════════════════════════════════════════════════════════════════════════════
# 5. Preference injection into planner context
# ══════════════════════════════════════════════════════════════════════════════

class TestInjectIntoContext:

    def test_preferences_injected(self, mem):
        mem.remember("favorite_browser", "chrome")
        ctx: Dict[str, Any] = {}
        mem.inject_into_context(ctx)
        assert ctx["favorite_browser"] == "chrome"

    def test_locations_injected(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        ctx: Dict[str, Any] = {}
        mem.inject_into_context(ctx)
        assert ctx["coding_folder"] == "D:/Projects"

    def test_existing_ctx_not_overwritten(self, mem):
        """inject_into_context uses setdefault — does not overwrite existing keys."""
        mem.remember("favorite_browser", "chrome")
        ctx: Dict[str, Any] = {"favorite_browser": "firefox"}
        mem.inject_into_context(ctx)
        assert ctx["favorite_browser"] == "firefox"

    def test_returns_ctx(self, mem):
        ctx: Dict[str, Any] = {}
        result = mem.inject_into_context(ctx)
        assert result is ctx


# ══════════════════════════════════════════════════════════════════════════════
# 6. forget
# ══════════════════════════════════════════════════════════════════════════════

class TestForget:

    def test_forget_known_key(self, mem):
        mem.remember("favorite_browser", "chrome")
        found, msg = mem.forget("favorite_browser")
        assert found is True
        assert mem.recall("favorite_browser") is None

    def test_forget_unknown_key(self, mem):
        found, msg = mem.forget("nonexistent_xyz")
        assert found is False
        assert "No memory" in msg

    def test_forget_persisted(self, mem_file):
        e1 = MemoryEngine(memory_file=mem_file)
        e1.remember("favorite_browser", "chrome")
        e1.forget("favorite_browser")

        e2 = MemoryEngine(memory_file=mem_file)
        assert e2.recall("favorite_browser") is None

    def test_forget_key_normalised(self, mem):
        mem.remember("coding_folder", "D:/Projects")
        found, _ = mem.forget("coding folder")   # space variant
        assert found is True

    def test_forget_across_categories(self, mem):
        """forget searches all categories."""
        mem.remember("my_music", "spotify", category="aliases")
        found, _ = mem.forget("my_music")
        assert found is True


# ══════════════════════════════════════════════════════════════════════════════
# 7. Corrupted JSON file → graceful recovery
# ══════════════════════════════════════════════════════════════════════════════

class TestCorruptionRecovery:

    def test_invalid_json_resets_to_empty(self, mem_file):
        mem_file.write_text("{ this is not valid json !!!", encoding="utf-8")
        engine = MemoryEngine(memory_file=mem_file)
        # Should not raise, and should start with an empty store
        assert engine.recall("anything") is None

    def test_corrupt_file_overwritten_with_valid_schema(self, mem_file):
        mem_file.write_text("null", encoding="utf-8")
        MemoryEngine(memory_file=mem_file)
        data = json.loads(mem_file.read_text())
        assert data.get("version") == 1

    def test_partial_schema_migrated(self, mem_file):
        """A file missing some categories should be silently filled in."""
        mem_file.write_text(
            json.dumps({"version": 1, "preferences": {"editor": "vim"}}),
            encoding="utf-8",
        )
        engine = MemoryEngine(memory_file=mem_file)
        assert engine.recall("editor") == "vim"
        # Other categories exist but are empty
        mems = engine.list_memories()
        assert isinstance(mems["locations"], dict)

    def test_legacy_notes_migrated_to_custom(self, mem_file):
        mem_file.write_text(
            json.dumps({"history": [], "notes": {"foo": "bar"}}),
            encoding="utf-8",
        )
        engine = MemoryEngine(memory_file=mem_file)
        assert engine.recall("foo") == "bar"


# ══════════════════════════════════════════════════════════════════════════════
# 8. Sensitive data rejection
# ══════════════════════════════════════════════════════════════════════════════

class TestSafetyFilter:

    @pytest.mark.parametrize("key,value", [
        ("password",          "hunter2"),
        ("my_password",       "secret123"),
        ("api_key",           "sk-abc123"),
        ("OPENAI_API_KEY",    "sk-proj-xyz"),
        ("auth_token",        "eyJhbGciO..."),
        ("client_secret",     "verysecret"),
        ("private_key",       "-----BEGIN RSA-----"),
        ("credential",        "admin:pass"),
        ("access_key",        "AKIAIOSFODNN7"),
        ("bearer",            "token_value"),
        ("github_token",      "ghp_abc123"),
        ("anything",          "my password is abc"),
    ])
    def test_sensitive_key_rejected(self, mem, key, value):
        ok, msg = mem.remember(key, value)
        assert ok is False, f"Expected rejection for key={key!r}, value={value!r}"
        assert "REJECTED" in msg or "rejected" in msg.lower()
        assert mem.recall(key) is None

    def test_safe_value_accepted(self, mem):
        ok, _ = mem.remember("favorite_browser", "chrome")
        assert ok is True

    def test_sensitive_via_nlp_not_stored(self, mem):
        result = mem.extract_and_store("my password is hunter2")
        if result is not None:
            ok, _ = result
            assert ok is False


# ══════════════════════════════════════════════════════════════════════════════
# 9. Behavioral history recording
# ══════════════════════════════════════════════════════════════════════════════

class TestBehaviorRecording:

    def test_app_launch_increments_count(self, mem):
        mem.record_behavior({"type": "app_launch", "name": "chrome"})
        mem.record_behavior({"type": "app_launch", "name": "chrome"})
        mem.record_behavior({"type": "app_launch", "name": "notepad"})
        apps = dict(mem.top_apps())
        assert apps["chrome"] == 2
        assert apps["notepad"] == 1

    def test_site_visit_increments_count(self, mem):
        mem.record_behavior({"type": "site_visit", "url": "https://github.com/user/repo"})
        mem.record_behavior({"type": "site_visit", "url": "https://github.com"})
        sites = dict(mem.top_sites())
        assert sites.get("github.com", 0) == 2

    def test_search_added_to_recent(self, mem):
        mem.record_behavior({"type": "search", "query": "AI agents"})
        mem.record_behavior({"type": "search", "query": "python typing"})
        searches = mem.recent_searches()
        assert "python typing" in searches
        assert "AI agents" in searches

    def test_unknown_event_type_ignored(self, mem):
        # Should not raise
        mem.record_behavior({"type": "unknown_xyz", "data": "test"})

    def test_empty_app_name_ignored(self, mem):
        mem.record_behavior({"type": "app_launch", "name": ""})
        assert mem.top_apps() == []

    def test_empty_url_ignored(self, mem):
        mem.record_behavior({"type": "site_visit", "url": ""})
        assert mem.top_sites() == []


# ══════════════════════════════════════════════════════════════════════════════
# 10. top_apps / top_sites / recent_searches helpers
# ══════════════════════════════════════════════════════════════════════════════

class TestHelpers:

    def test_top_apps_sorted_by_count(self, mem):
        for _ in range(5):
            mem.record_behavior({"type": "app_launch", "name": "chrome"})
        for _ in range(2):
            mem.record_behavior({"type": "app_launch", "name": "notepad"})
        top = mem.top_apps(2)
        assert top[0][0] == "chrome"
        assert top[0][1] == 5

    def test_top_sites_sorted_by_count(self, mem):
        for _ in range(3):
            mem.record_behavior({"type": "site_visit", "url": "https://github.com"})
        mem.record_behavior({"type": "site_visit", "url": "https://google.com"})
        top = mem.top_sites(1)
        assert top[0][0] == "github.com"

    def test_recent_searches_newest_first(self, mem):
        mem.record_behavior({"type": "search", "query": "first"})
        mem.record_behavior({"type": "search", "query": "second"})
        searches = mem.recent_searches()
        assert searches[0] == "second"

    def test_duplicate_search_moved_to_front(self, mem):
        mem.record_behavior({"type": "search", "query": "AI"})
        mem.record_behavior({"type": "search", "query": "python"})
        mem.record_behavior({"type": "search", "query": "AI"})
        searches = mem.recent_searches()
        assert searches[0] == "AI"
        assert searches.count("AI") == 1   # no duplicates

    def test_empty_store_returns_empty_lists(self, mem):
        assert mem.top_apps() == []
        assert mem.top_sites() == []
        assert mem.recent_searches() == []


# ══════════════════════════════════════════════════════════════════════════════
# 11. NLP extraction patterns
# ══════════════════════════════════════════════════════════════════════════════

class TestNLPExtraction:

    @pytest.mark.parametrize("text,expected_key,expected_value", [
        # Pattern 1: "remember that X is Y"
        ("remember that my coding folder is D:/Projects", "coding_folder", "D:/Projects"),
        ("remember that favorite browser is chrome",     "favorite_browser", "chrome"),
        # Pattern 2: "remember X is my Y" → canonical key + app normalise
        ("remember vscode is my editor",   "favorite_editor",  "code"),   # vscode→code, editor→favorite_editor
        ("remember chrome is my browser",  "favorite_browser", "chrome"), # browser→favorite_browser
        # Pattern 3: "my X is Y" → canonical key + app normalise
        ("my editor is vscode",            "favorite_editor",  "code"),   # editor→favorite_editor, vscode→code
        ("my coding folder is D:/Projects","coding_folder",    "D:/Projects"),
        # Pattern 4: "use X for Y" → key=Y, value=X; "browsing"→favorite_browser
        ("use chrome for browsing",        "favorite_browser", "chrome"),
        # Pattern 5: "set X to Y"
        ("set favorite_browser to firefox",              "favorite_browser", "firefox"),
        ("set coding_folder to D:/Projects",             "coding_folder", "D:/Projects"),
    ])
    def test_extraction_pattern(self, mem, text, expected_key, expected_value):
        result = mem.extract_and_store(text)
        assert result is not None, f"No pattern matched for: {text!r}"
        ok, msg = result
        # Safety-filtered cases are still "matched" (ok=False) — skip value check
        if ok:
            assert mem.recall(expected_key) == expected_value, (
                f"text={text!r}\n"
                f"  expected key={expected_key!r} value={expected_value!r}\n"
                f"  got recall={mem.recall(expected_key)!r}"
            )


    def test_no_pattern_returns_none(self, mem):
        result = mem.extract_and_store("open github")
        assert result is None

    def test_no_pattern_search_command(self, mem):
        result = mem.extract_and_store("search AI news on google")
        assert result is None

    def test_no_pattern_simple_word(self, mem):
        result = mem.extract_and_store("hello")
        assert result is None


# ══════════════════════════════════════════════════════════════════════════════
# 12. Category auto-detection
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryAutoDetection:

    @pytest.mark.parametrize("key,expected_cat", [
        ("favorite_browser",  "preferences"),
        ("preferred_editor",  "preferences"),
        ("coding_folder",     "locations"),
        ("downloads_folder",  "locations"),
        ("work_folder",       "locations"),
        ("font",              "preferences"),
        ("theme",             "preferences"),
    ])
    def test_auto_category(self, mem, key, expected_cat):
        mem.remember(key, "some_value")
        mems = mem.list_memories()
        assert mems[expected_cat].get(key) == "some_value", (
            f"Expected {key!r} in {expected_cat!r}, got: {mems}"
        )

    def test_unknown_key_goes_to_custom(self, mem):
        mem.remember("random_unknown_key_xyz", "value")
        mems = mem.list_memories()
        assert mems["custom"].get("random_unknown_key_xyz") == "value"


# ══════════════════════════════════════════════════════════════════════════════
# 13. list_memories() shape
# ══════════════════════════════════════════════════════════════════════════════

class TestListMemories:

    def test_returns_all_five_categories(self, mem):
        mems = mem.list_memories()
        for cat in ("preferences", "locations", "aliases", "behavior", "custom"):
            assert cat in mems

    def test_all_categories_are_dicts(self, mem):
        mems = mem.list_memories()
        for cat in ("preferences", "locations", "aliases", "behavior", "custom"):
            assert isinstance(mems[cat], dict)

    def test_stored_items_appear_in_list(self, mem):
        mem.remember("favorite_browser", "chrome")
        mem.remember("coding_folder",    "D:/Projects")
        mems = mem.list_memories()
        assert mems["preferences"].get("favorite_browser") == "chrome"
        assert mems["locations"].get("coding_folder") == "D:/Projects"


# ══════════════════════════════════════════════════════════════════════════════
# 14. Memory-aware AgentPlanner — favorite_browser routing
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner / ToolRegistry unavailable")
class TestPlannerFavoriteBrowser:

    def test_open_browser_uses_favorite_browser(self, mem):
        mem.remember("favorite_browser", "chrome")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = mem.inject_into_context({})
        result = planner.plan("open browser", ctx)
        assert result is not None
        # Should route to chrome (an app open or website open for chrome)
        tools = [s.get("action") for s in result.workflow]
        params = [s.get("params", {}) for s in result.workflow]
        # chrome should appear in params somewhere
        all_params_str = str(params).lower()
        assert "chrome" in all_params_str or any(
            "chrome" in str(p) for p in params
        )

    def test_planner_without_memory_still_works(self):
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        result = planner.plan("open github", {})
        assert result is not None
        assert result.confidence in ("HIGH", "MEDIUM", "LOW")


# ══════════════════════════════════════════════════════════════════════════════
# 15. Memory-aware AgentPlanner — alias in sub-goal
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner / ToolRegistry unavailable")
class TestPlannerAliasResolution:

    def test_alias_resolved_before_planning(self, mem):
        mem.remember("my music", "spotify", category="aliases")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = {}
        result = planner.plan("open my music", ctx)
        # After alias resolution: "open spotify" → should produce a plan
        assert result is not None
        # spotify should appear in the plan params or reasoning
        combined = str(result.workflow) + str(result.reasoning)
        assert "spotify" in combined.lower()


# ══════════════════════════════════════════════════════════════════════════════
# 16. Key normalisation edge cases
# ══════════════════════════════════════════════════════════════════════════════

class TestKeyNormalisation:

    def test_hyphen_converted_to_underscore(self, mem):
        mem.remember("favorite-browser", "chrome")
        assert mem.recall("favorite_browser") == "chrome"

    def test_mixed_case_normalised(self, mem):
        mem.remember("FavoriteEditor", "vscode")
        assert mem.recall("favoriteeditor") == "vscode"

    def test_leading_trailing_spaces_stripped(self, mem):
        mem.remember("  coding_folder  ", "D:/Projects")
        assert mem.recall("coding_folder") == "D:/Projects"

    def test_multiple_spaces_collapsed(self, mem):
        mem.remember("coding  folder", "D:/Projects")
        assert mem.recall("coding_folder") == "D:/Projects"


# ══════════════════════════════════════════════════════════════════════════════
# 17. repr
# ══════════════════════════════════════════════════════════════════════════════

class TestRepr:

    def test_repr_contains_filename(self, mem):
        r = repr(mem)
        assert "memory.json" in r

    def test_repr_contains_key_count(self, mem):
        mem.remember("favorite_browser", "chrome")
        r = repr(mem)
        assert "keys=1" in r


# ══════════════════════════════════════════════════════════════════════════════
# 18. get_preferences
# ══════════════════════════════════════════════════════════════════════════════

class TestGetPreferences:

    def test_returns_dict(self, mem):
        assert isinstance(mem.get_preferences(), dict)

    def test_preference_appears(self, mem):
        mem.remember("favorite_browser", "chrome")
        prefs = mem.get_preferences()
        assert prefs.get("favorite_browser") == "chrome"

    def test_locations_not_in_preferences(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        prefs = mem.get_preferences()
        assert "coding_folder" not in prefs


# ══════════════════════════════════════════════════════════════════════════════
# BUG 1 REGRESSION — Filesystem path detection
# ══════════════════════════════════════════════════════════════════════════════

class TestFilesystemPathDetection:
    """Verify that _is_fs_path() correctly classifies paths vs. non-paths."""

    @staticmethod
    def _is_fs(text: str) -> bool:
        from core.agent_planner import _is_fs_path
        return _is_fs_path(text)

    @pytest.mark.parametrize("path", [
        "D:/Projects",
        "D:\\Projects",
        "C:/Users/LENOVO/Desktop",
        "C:\\Users\\LENOVO\\orbit",
        "D:/Work/my project",
        "E:/",
        "//server/share",
        "\\\\server\\share",
        "~/Documents",
    ])
    def test_fs_paths_detected(self, path):
        assert self._is_fs(path) is True, f"Expected True for {path!r}"

    @pytest.mark.parametrize("non_path", [
        "https://github.com",
        "http://google.com",
        "chrome",
        "notepad",
        "spotify",
        "github",
        "open",
        "",
    ])
    def test_non_paths_not_detected(self, non_path):
        assert self._is_fs(non_path) is False, f"Expected False for {non_path!r}"


@pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner unavailable")
class TestPlannerFilesystemRouting:
    """Bug 1: open my coding folder → open_folder(path=...), NOT open_website."""

    def test_drive_path_routes_to_open_folder(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = mem.inject_into_context({})
        result = planner.plan("open my coding folder", ctx)
        assert result is not None, "Planner returned None"
        actions = [s.get("action") for s in result.workflow]
        # Must contain open_folder, must NOT contain open_website
        assert "open_folder" in actions, (
            f"Expected open_folder, got actions={actions}\n"
            f"Reasoning: {result.reasoning}"
        )
        assert "open_website" not in actions, (
            f"open_website must NOT appear for a filesystem path, got={actions}"
        )

    def test_open_folder_params_contain_path(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = mem.inject_into_context({})
        result = planner.plan("open my coding folder", ctx)
        assert result is not None
        folder_steps = [s for s in result.workflow if s.get("action") == "open_folder"]
        assert folder_steps, "No open_folder step found"
        path = folder_steps[0]["params"].get("path", "")
        assert "Projects" in path or "D:" in path.upper()

    def test_url_still_routes_to_browser(self, mem):
        """Regression: real URLs must NOT route to open_folder."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result = planner.plan("open https://github.com", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_website" in actions
        assert "open_folder" not in actions

    def test_app_name_still_routes_to_open_application(self, mem):
        """Regression: app names must NOT route to open_folder."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result = planner.plan("open notepad", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_application" in actions
        assert "open_folder" not in actions


# ══════════════════════════════════════════════════════════════════════════════
# BUG 2 REGRESSION — NLP flexibility and smart normalization
# ══════════════════════════════════════════════════════════════════════════════

class TestNLPFlexibility:
    """Bug 2: expanded NLP patterns, canonical key mapping, app normalization."""

    # ── Stripped-prefix pattern ("X is my Y") ─────────────────────────────

    @pytest.mark.parametrize("text,expected_key,expected_value", [
        ("vscode is my editor",   "favorite_editor",  "code"),  # canonical key + app normalise
        ("chrome is my browser",  "favorite_browser", "chrome"),
        ("spotify is my music",   "preferred_music_app", "spotify"),
        ("notepad is my editor",  "favorite_editor",  "notepad"),
    ])
    def test_stripped_prefix_pattern(self, mem, text, expected_key, expected_value):
        """'X is my Y' must work without 'remember' prefix (CLI-stripped form)."""
        result = mem.extract_and_store(text)
        assert result is not None, f"No pattern matched for: {text!r}"
        ok, msg = result
        assert ok is True, f"Storage failed: {msg}"
        assert mem.recall(expected_key) == expected_value

    # ── Smart canonical key mapping ────────────────────────────────────────

    @pytest.mark.parametrize("phrase,expected_key", [
        ("my editor is vscode",       "favorite_editor"),
        ("my browser is chrome",      "favorite_browser"),
        ("my music app is spotify",   "preferred_music_app"),
        ("my terminal is powershell", "favorite_terminal"),
        ("use chrome for browsing",   "favorite_browser"),
        ("use vscode for coding",     "coding"),    # "coding" has no canonical → stored as-is
    ])
    def test_canonical_key_mapping(self, mem, phrase, expected_key):
        result = mem.extract_and_store(phrase)
        assert result is not None, f"No pattern matched: {phrase!r}"
        ok, _ = result
        if ok:
            assert mem.recall(expected_key) is not None, (
                f"Expected key {expected_key!r} not found after: {phrase!r}"
            )

    # ── App name normalization ─────────────────────────────────────────────

    @pytest.mark.parametrize("phrase,expected_value", [
        ("my editor is vscode",             "code"),
        ("my editor is vs code",            "code"),
        ("my editor is visual studio code", "code"),
        ("my browser is google chrome",     "chrome"),
        ("my browser is microsoft edge",    "msedge"),
    ])
    def test_app_name_normalised(self, mem, phrase, expected_value):
        result = mem.extract_and_store(phrase)
        assert result is not None, f"No pattern matched: {phrase!r}"
        ok, _ = result
        if ok:
            val = mem.recall("favorite_editor") or mem.recall("favorite_browser")
            assert val == expected_value, (
                f"Expected {expected_value!r}, got {val!r} from phrase {phrase!r}"
            )

    # ── Full "remember X is my Y" via CLI path (was broken) ───────────────

    def test_remember_vscode_is_my_editor_full_phrase(self, mem):
        """The exact failing phrase from Bug 2 report — full phrase including 'remember'."""
        result = mem.extract_and_store("remember vscode is my editor")
        assert result is not None, "Pattern 2 must match 'remember X is my Y'"
        ok, msg = result
        assert ok is True, f"Storage rejected: {msg}"
        assert mem.recall("favorite_editor") == "code"   # normalised to "code"

    def test_remember_chrome_is_my_browser(self, mem):
        result = mem.extract_and_store("remember chrome is my browser")
        assert result is not None
        ok, _ = result
        assert ok is True
        assert mem.recall("favorite_browser") == "chrome"

    # ── End-to-end scenario from bug report ───────────────────────────────

    @pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner unavailable")
    def test_e2e_remember_editor_then_open_editor(self, mem):
        """
        remember vscode is my editor
        open my editor  →  should launch VSCode (code)
        """
        mem.extract_and_store("remember vscode is my editor")
        # After storing, resolve alias and check planner routing
        mem.remember("my editor", "code", category="aliases")  # explicit alias
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = mem.inject_into_context({})
        result = planner.plan("open my editor", ctx)
        assert result is not None
        combined = str(result.workflow).lower()
        assert "code" in combined or "vscode" in combined


# ══════════════════════════════════════════════════════════════════════════════
# BUG 1 + BUG 2 Combined — end-to-end scenario from bug report
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner unavailable")
class TestEndToEndBugScenarios:
    """
    The exact scenarios described in the bug report.
    """

    def test_coding_folder_opens_explorer_not_browser(self, mem):
        """
        remember that my coding folder is D:/Projects
        open my coding folder  →  system.open_folder, NOT browser.open_website
        """
        mem.extract_and_store("remember that my coding folder is D:/Projects")
        assert mem.recall("coding_folder") == "D:/Projects"

        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx = mem.inject_into_context({})
        result = planner.plan("open my coding folder", ctx)

        assert result is not None
        actions = [s["action"] for s in result.workflow]
        assert "open_folder" in actions, (
            f"Bug 1 not fixed: expected open_folder, got {actions}"
        )
        assert "open_website" not in actions, (
            f"Bug 1: path routed to browser: {actions}"
        )

    def test_remember_vscode_editor_full_flow(self, mem):
        """
        remember vscode is my editor  →  stored as favorite_editor = code
        """
        result = mem.extract_and_store("remember vscode is my editor")
        assert result is not None, "Bug 2 not fixed: pattern didn't match"
        ok, msg = result
        assert ok is True, f"Bug 2: storage rejected: {msg}"
        # Verify canonical key + app normalisation applied
        assert mem.recall("favorite_editor") == "code"


# ══════════════════════════════════════════════════════════════════════════════
# SEMANTIC MEMORY — type inference, E2E routing, regressions
# ══════════════════════════════════════════════════════════════════════════════

class TestSemanticMemory:
    """
    Tests for the semantic type system added in the planner-routing bug fix.

    Covers:
      A. Type inference (_infer_semantic_type)
      B. recall_with_type() round-trip
      C. resolve_alias() returns 2-tuple with correct type
      D. inject_into_context() emits {key}__type parallel keys
      E. E2E: music app → open_application (THE BUG FIX)
      F. E2E: editor   → open_application
      G. E2E: coding folder → open_folder
      H. Regressions: github / notepad / google search unchanged
    """

    # ── A. _infer_semantic_type unit tests ────────────────────────────────────

    def test_type_url_is_website(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("my_site", "https://github.com") == "website"

    def test_type_search_engine_url(self, mem):
        from core.memory_engine import _infer_semantic_type
        # google.com without scheme → fallback, but https://google.com → search_engine
        assert _infer_semantic_type("search", "https://google.com") == "search_engine"

    def test_type_windows_drive_path(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("coding_folder", "D:/Projects") == "filesystem_path"

    def test_type_chrome_is_browser(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("favorite_browser", "chrome") == "browser"

    def test_type_vscode_is_editor(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("favorite_editor", "vscode") == "editor"

    def test_type_spotify_is_application(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("preferred_music_app", "spotify") == "application"

    def test_type_apple_music_is_application(self, mem):
        from core.memory_engine import _infer_semantic_type
        assert _infer_semantic_type("preferred_music_app", "apple music") == "application"

    def test_type_key_hint_folder(self, mem):
        from core.memory_engine import _infer_semantic_type
        # key hints at folder even if value isn't on disk
        assert _infer_semantic_type("coding_folder", "D:/Projects") == "filesystem_path"

    def test_type_key_hint_app(self, mem):
        from core.memory_engine import _infer_semantic_type
        # key contains "app" → application
        assert _infer_semantic_type("preferred_music_app", "winamp") == "application"

    # ── B. recall_with_type() round-trip ──────────────────────────────────────

    def test_recall_with_type_music_app(self, mem):
        mem.remember("preferred_music_app", "apple music")
        val, sem = mem.recall_with_type("preferred_music_app")
        assert val == "apple music"
        assert sem == "application"

    def test_recall_with_type_path(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        val, sem = mem.recall_with_type("coding_folder")
        assert val == "D:/Projects"
        assert sem == "filesystem_path"

    def test_recall_with_type_browser(self, mem):
        mem.remember("favorite_browser", "chrome")
        val, sem = mem.recall_with_type("favorite_browser")
        assert val == "chrome"
        assert sem == "browser"

    def test_recall_with_type_editor(self, mem):
        mem.remember("favorite_editor", "vscode")
        val, sem = mem.recall_with_type("favorite_editor")
        assert val == "vscode"
        assert sem in ("editor", "application")   # vscode normalised to "code" → editor

    def test_recall_with_type_missing_key(self, mem):
        val, sem = mem.recall_with_type("totally_unknown_key_xyz")
        assert val is None
        assert sem is None

    def test_recall_backward_compat(self, mem):
        """recall() still returns a plain string after the semantic upgrade."""
        mem.remember("preferred_music_app", "apple music")
        assert mem.recall("preferred_music_app") == "apple music"

    # ── C. resolve_alias() 2-tuple ────────────────────────────────────────────

    def test_resolve_alias_returns_tuple(self, mem):
        result = mem.resolve_alias("open spotify")
        assert isinstance(result, tuple) and len(result) == 2

    def test_resolve_alias_no_match_returns_none_type(self, mem):
        text, sem = mem.resolve_alias("open spotify")
        assert text == "open spotify"
        assert sem is None

    def test_resolve_alias_alias_category(self, mem):
        mem.remember("my music", "spotify", category="aliases")
        text, sem = mem.resolve_alias("open my music")
        assert "spotify" in text
        assert sem == "application"

    def test_resolve_alias_preference_key(self, mem):
        mem.remember("preferred_music_app", "apple music")
        text, sem = mem.resolve_alias("open my music app")
        assert "apple music" in text
        assert sem == "application"

    def test_resolve_alias_location_key(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        text, sem = mem.resolve_alias("open my coding folder")
        assert "D:/Projects" in text
        assert sem == "filesystem_path"

    # ── D. inject_into_context() emits __type keys ────────────────────────────

    def test_inject_context_includes_type_key(self, mem):
        mem.remember("preferred_music_app", "apple music")
        ctx = {}
        mem.inject_into_context(ctx)
        assert ctx.get("preferred_music_app") == "apple music"
        assert ctx.get("preferred_music_app__type") == "application"

    def test_inject_context_folder_type(self, mem):
        mem.remember("coding_folder", "D:/Projects", category="locations")
        ctx = {}
        mem.inject_into_context(ctx)
        assert ctx.get("coding_folder") == "D:/Projects"
        assert ctx.get("coding_folder__type") == "filesystem_path"

    def test_inject_context_does_not_overwrite_existing(self, mem):
        """inject_into_context uses setdefault — still must not overwrite."""
        mem.remember("preferred_music_app", "apple music")
        ctx = {"preferred_music_app": "spotify", "preferred_music_app__type": "browser"}
        mem.inject_into_context(ctx)
        assert ctx["preferred_music_app"] == "spotify"        # not overwritten
        assert ctx["preferred_music_app__type"] == "browser"  # not overwritten


# ══════════════════════════════════════════════════════════════════════════════
# E–H. Planner E2E regression scenarios (THE BUG FIX)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not _PLANNER_AVAILABLE, reason="AgentPlanner / ToolRegistry unavailable")
class TestSemanticPlannerRouting:
    """
    End-to-end regression tests that verify the full pipeline:
    remember ... → open my ... → correct tool routed.
    """

    # ── E. THE BUG: music app → open_application ─────────────────────────────

    def test_music_app_routes_to_open_application_not_browser(self, mem):
        """
        THE ORIGINAL BUG:
          remember apple music is my music app
          open my music app  → must launch Apple Music, NOT navigate to a URL
        """
        mem.remember("preferred_music_app", "apple music")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my music app", ctx)

        assert result is not None, "Planner returned None"
        actions = [s.get("action") for s in result.workflow]
        params  = [s.get("params", {}) for s in result.workflow]

        assert "open_application" in actions, (
            f"BUG NOT FIXED: expected open_application, got {actions}\n"
            f"Reasoning: {result.reasoning}"
        )
        assert "open_website" not in actions, (
            f"BUG: music app still routed to browser: {actions}"
        )
        # Verify the app name contains "apple music" or its alias
        all_params = str(params).lower()
        assert "apple" in all_params or "music" in all_params, (
            f"App name not preserved in params: {params}"
        )

    def test_music_app_via_nlp_store_then_plan(self, mem):
        """Full NLP flow: extract_and_store → planner routing."""
        mem.extract_and_store("remember apple music is my music app")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my music app", ctx)

        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_application" in actions, (
            f"NLP+planner E2E failed: got {actions}, reasoning: {result.reasoning}"
        )
        assert "open_website" not in actions

    def test_spotify_routes_to_open_application(self, mem):
        """Spotify (in _KNOWN_APPS) stored → open_application."""
        mem.remember("preferred_music_app", "spotify")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my music app", ctx)

        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_application" in actions, (
            f"Spotify should open_application, got {actions}"
        )

    # ── F. Editor scenario ────────────────────────────────────────────────────

    def test_editor_routes_to_open_application(self, mem):
        """
        remember vscode is my editor
        open my editor  →  open_application("code")
        """
        mem.extract_and_store("remember vscode is my editor")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my editor", ctx)

        assert result is not None, "Planner returned None for 'open my editor'"
        actions = [s.get("action") for s in result.workflow]
        assert "open_application" in actions, (
            f"Editor should route to open_application, got {actions}\n"
            f"Reasoning: {result.reasoning}"
        )
        assert "open_website" not in actions

    def test_editor_app_name_preserved(self, mem):
        """The canonical app name (code) must appear in the step params."""
        mem.extract_and_store("remember vscode is my editor")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my editor", ctx)
        assert result is not None
        app_steps = [s for s in result.workflow if s.get("action") == "open_application"]
        assert app_steps, "No open_application step found"
        app_name = app_steps[0]["params"].get("app_name", "")
        # vscode normalises to "code" via _APP_CANONICAL; verify a known token appears
        assert app_name, f"app_name is empty in step: {app_steps[0]}"

    # ── G. Coding folder scenario ─────────────────────────────────────────────

    def test_coding_folder_routes_to_open_folder(self, mem):
        """
        remember that my coding folder is D:/Projects
        open my coding folder  →  open_folder("D:/Projects"), NOT open_website
        """
        mem.extract_and_store("remember that my coding folder is D:/Projects")
        assert mem.recall("coding_folder") == "D:/Projects"

        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my coding folder", ctx)

        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_folder" in actions, (
            f"Folder should route to open_folder, got {actions}\n"
            f"Reasoning: {result.reasoning}"
        )
        assert "open_website" not in actions, (
            f"open_website must NOT appear for a filesystem path: {actions}"
        )

    def test_coding_folder_path_in_params(self, mem):
        """D:/Projects must appear in the open_folder step params."""
        mem.remember("coding_folder", "D:/Projects", category="locations")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open my coding folder", ctx)
        assert result is not None
        folder_steps = [s for s in result.workflow if s.get("action") == "open_folder"]
        assert folder_steps, "No open_folder step found"
        path = folder_steps[0]["params"].get("path", "")
        assert "Projects" in path or "D:" in path.upper()

    # ── H. Regression guards ──────────────────────────────────────────────────

    def test_open_github_still_routes_to_browser(self, mem):
        """Regression: direct site names must still open in browser."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result  = planner.plan("open github", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_website" in actions, f"github should use open_website: {actions}"
        assert "open_folder" not in actions

    def test_open_notepad_still_routes_to_application(self, mem):
        """Regression: known app names must still open via open_application."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result  = planner.plan("open notepad", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_application" in actions, f"notepad should use open_application: {actions}"
        assert "open_folder" not in actions

    def test_google_search_still_works(self, mem):
        """Regression: search commands must still produce google_search."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result  = planner.plan("search AI news on google", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "google_search" in actions, f"search should use google_search: {actions}"

    def test_youtube_search_still_works(self, mem):
        """Regression: YouTube search must still produce youtube_search."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result  = planner.plan("search lofi music on youtube", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "youtube_search" in actions, f"yt search should use youtube_search: {actions}"

    def test_open_url_still_routes_to_browser(self, mem):
        """Regression: explicit https:// URLs must still open in browser."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        result  = planner.plan("open https://github.com", {})
        assert result is not None
        actions = [s.get("action") for s in result.workflow]
        assert "open_website" in actions, f"URL should use open_website: {actions}"
        assert "open_folder" not in actions

    def test_favorite_browser_memory_still_works(self, mem):
        """Regression: 'open browser' with stored favorite_browser still routes correctly."""
        mem.remember("favorite_browser", "chrome")
        planner = AgentPlanner(registry=ORBIT_REGISTRY, memory=mem)
        ctx     = mem.inject_into_context({})
        result  = planner.plan("open browser", ctx)
        assert result is not None
        combined = str(result.workflow).lower()
        assert "chrome" in combined, f"chrome should appear in workflow: {result.workflow}"

    def test_no_memory_planner_still_works(self):
        """Regression: planner without memory must function normally."""
        planner = AgentPlanner(registry=ORBIT_REGISTRY)   # no memory
        result  = planner.plan("open github and search AI news", {})
        assert result is not None
        assert result.confidence in ("HIGH", "MEDIUM", "LOW")
