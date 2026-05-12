"""
ORBIT — core/memory_engine.py
==============================
Persistent long-term memory for the ORBIT AI assistant.

Architecture
------------
  MemoryEngine is the *long-term* complement to ContextEngine (short-term).

  ContextEngine   — resets each ORBIT session (session-scoped, in-memory)
  MemoryEngine    — persists across restarts via orbit/data/memory.json

Memory categories
-----------------
  preferences   — favourite browser, editor, music app, …
  locations     — coding_folder, downloads_folder, work_folder, …
  aliases       — "my music" → spotify, "work project" → D:/Work, …
  behavior      — app launch counts, site visit counts, recent searches
  custom        — anything that doesn't fit the above

NLP extraction
--------------
  extract_and_store(text) recognises patterns like:
    "remember that my coding folder is D:/Projects"
    "my editor is vscode"
    "use chrome for browsing"
    "remember vscode is my editor"
    "set favorite_browser to chrome"
    "coding folder = D:/Projects"

Safety
------
  Sensitive keys/values are ALWAYS rejected. Blocked terms (case-insensitive):
    password, passwd, api_key, apikey, secret, token, auth, credential,
    private_key, access_key, client_secret

Logging
-------
  Every mutation logs via the [MEMORY] prefix — no external dependency.

Integration points
------------------
  ORBITRuntime (main.py)
    ├── memory.extract_and_store(raw_command)   ← on every command
    ├── memory.record_behavior(event)           ← after execution
    └── memory.inject_into_context(ctx)        ← before planning

  AgentPlanner (core/agent_planner.py)
    ├── memory.inject_into_context(context)    ← preference injection
    └── memory.resolve_alias(sub_goal)         ← alias resolution

CLI (main.py)
    memories        — list all memories
    remember <text> — NLP extraction + store
    forget <key>    — delete a memory
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Logger ────────────────────────────────────────────────────────────────────
log = logging.getLogger("orbit.memory")

# ── File path ─────────────────────────────────────────────────────────────────
_MEMORY_FILE = Path(__file__).resolve().parent.parent / "data" / "memory.json"

# ── Schema version ────────────────────────────────────────────────────────────
_SCHEMA_VERSION = 1

# ── Valid category names ───────────────────────────────────────────────────────
CATEGORIES = ("preferences", "locations", "aliases", "behavior", "custom")

# ── Semantic type system ───────────────────────────────────────────────────────
# Every stored memory value carries an optional semantic type so the planner
# can route execution correctly without re-classifying the raw string.
SEMANTIC_TYPES = frozenset({
    "application",      # any launchable desktop/UWP app
    "filesystem_path",  # Windows/UNC/tilde path → open in Explorer
    "website",          # https:// URL → open in browser
    "browser",          # browser app (chrome, firefox, …)
    "editor",           # text / code editor (code, notepad++, …)
    "folder",           # explicit folder path alias
    "search_engine",    # search-engine home page
    "string",           # plain string with no semantic meaning (default)
})

# ── Known-name lookup sets for automatic type inference ───────────────────────
_KNOWN_BROWSERS: frozenset = frozenset({
    "chrome", "google chrome", "firefox", "mozilla firefox",
    "msedge", "edge", "microsoft edge", "opera", "opera gx",
    "brave", "vivaldi", "safari", "chromium",
})
_KNOWN_EDITORS: frozenset = frozenset({
    "code", "vscode", "vs code", "visual studio code",
    "notepad", "notepad++", "notepad plusplus",
    "sublime", "sublime text", "atom", "vim", "nvim", "neovim",
    "emacs", "nano", "gedit", "kate", "pycharm", "idea",
    "intellij idea", "webstorm", "clion", "goland",
    "rubymine", "rider", "eclipse", "netbeans",
})
_KNOWN_APPS: frozenset = frozenset({
    # Music / media
    "spotify", "apple music", "itunes", "vlc", "vlc media player",
    "windows media player", "wmplayer", "groove music",
    "amazon music", "tidal", "deezer", "youtube music",
    "winamp", "foobar2000", "foobar",
    # Productivity
    "excel", "word", "winword", "powerpoint", "powerpnt",
    "onenote", "outlook", "teams", "microsoft teams",
    "slack", "discord", "zoom", "skype",
    "notion", "obsidian", "logseq",
    # Utilities
    "calculator", "calc", "paint", "mspaint", "snipping tool",
    "taskmgr", "task manager", "regedit", "cmd", "powershell",
    "wt", "windows terminal", "explorer", "file explorer",
    "7zip", "winrar", "winzip",
    # Dev
    "git", "github desktop", "sourcetree", "postman", "insomnia",
    "docker", "gitkraken", "dbeaver", "tableplus",
    # Creative
    "photoshop", "illustrator", "gimp", "inkscape", "figma",
    "blender", "premiere", "after effects", "davinci resolve",
    # Gaming
    "steam", "epic games", "epicgames",
})
_KNOWN_SEARCH_ENGINES: frozenset = frozenset({
    "google", "bing", "duckduckgo", "yahoo", "baidu",
    "yandex", "startpage", "ecosia",
})
# Filesystem path regex (reused from agent_planner)
_MEM_FS_PATH_RE = re.compile(
    r"(?:"
    r"[a-zA-Z]:[/\\]"   # Windows drive  D:/ or D:\\
    r"|^[/\\]{2}"        # UNC path       //server or \\\\server
    r"|^~[/\\]"          # Tilde home     ~/projects
    r")",
    re.IGNORECASE,
)


def _infer_semantic_type(key: str, value: str) -> str:
    """
    Infer the semantic type of a memory value from its content and storage key.

    Rules (checked in priority order):
      1. Explicit URL scheme → "website"
      2. Filesystem path pattern → "filesystem_path"
      3. Value is a known browser name → "browser"
      4. Value is a known editor name → "editor"
      5. Key hints at a folder/path location → "filesystem_path" (if value exists on disk)
      6. Value is a known application name → "application"
      7. Key hints at a web/search context → "website"
      8. Fallback → "string"
    """
    v_lower = value.strip().lower()
    k_lower = key.strip().lower()

    # 1. Explicit URL
    if re.match(r"https?://", value, re.IGNORECASE):
        if any(se in v_lower for se in _KNOWN_SEARCH_ENGINES):
            return "search_engine"
        return "website"

    # 2. Filesystem path
    if _MEM_FS_PATH_RE.search(value):
        return "filesystem_path"
    # Also check if the value exists on disk (relative paths)
    try:
        if os.path.exists(value) and os.path.isdir(value):
            return "filesystem_path"
    except (ValueError, OSError):
        pass

    # 3. Known browser
    if v_lower in _KNOWN_BROWSERS:
        return "browser"

    # 4. Known editor
    if v_lower in _KNOWN_EDITORS:
        return "editor"

    # 5. Key implies a location/folder and value looks path-like
    _LOC_KEY_HINTS = ("folder", "directory", "path", "dir", "workspace", "location")
    if any(hint in k_lower for hint in _LOC_KEY_HINTS):
        return "filesystem_path"

    # 6. Known application
    if v_lower in _KNOWN_APPS:
        return "application"

    # 7. Key implies application/preference
    _APP_KEY_HINTS = ("app", "application", "player", "editor", "browser",
                      "terminal", "shell", "ide", "tool")
    if any(hint in k_lower for hint in _APP_KEY_HINTS):
        return "application"

    # 8. Key implies a website/search
    _WEB_KEY_HINTS = ("site", "website", "url", "search_engine", "homepage")
    if any(hint in k_lower for hint in _WEB_KEY_HINTS):
        return "website"

    return "string"

# ── Safety filter — blocked key/value substrings (case-insensitive) ───────────
_BLOCKED_TERMS = (
    "password", "passwd", "api_key", "apikey", "api key",
    "secret", "token", "auth", "credential", "private_key",
    "access_key", "client_secret", "bearer", "sk-", "pk-",
)

# ── NLP patterns ──────────────────────────────────────────────────────────────
# Each tuple: (compiled regex, key_group, value_group, optional category hint)
_NLP_PATTERNS: List[Tuple[re.Pattern, int, int, Optional[str]]] = [
    # "remember that my coding folder is D:/Projects"
    # "remember that favorite browser is chrome"
    (re.compile(
        r"remember\s+that\s+(?:my\s+)?(.+?)\s+is\s+(.+)",
        re.IGNORECASE,
    ), 1, 2, None),

    # "remember vscode is my editor"  →  key=editor, value=vscode
    (re.compile(
        r"remember\s+(.+?)\s+is\s+my\s+(.+)",
        re.IGNORECASE,
    ), 2, 1, None),

    # "vscode is my editor"  →  key=editor, value=vscode
    # (handles CLI where 'remember ' prefix has been stripped)
    (re.compile(
        r"^(.+?)\s+is\s+my\s+(.+)$",
        re.IGNORECASE,
    ), 2, 1, None),

    # "my coding folder is D:/Projects"
    # "my editor is vscode"
    (re.compile(
        r"my\s+(.+?)\s+is\s+(.+)",
        re.IGNORECASE,
    ), 1, 2, None),

    # "use chrome for browsing" → key=favorite_browser, value=chrome
    (re.compile(
        r"use\s+(.+?)\s+for\s+(?:my\s+)?(.+)",
        re.IGNORECASE,
    ), 2, 1, None),   # note: key=group2, value=group1

    # "set favorite_browser to chrome"
    # "set coding_folder to D:/Projects"
    (re.compile(
        r"set\s+(.+?)\s+to\s+(.+)",
        re.IGNORECASE,
    ), 1, 2, None),

    # "coding folder = D:/Projects"
    (re.compile(
        r"(.+?)\s*=\s*(.+)",
        re.IGNORECASE,
    ), 1, 2, None),
]

# ── Category hint keywords ─────────────────────────────────────────────────────
# Used to auto-assign a category when extract_and_store can't determine one.
_CAT_HINTS: Dict[str, str] = {
    # Preferences
    "browser":     "preferences",
    "editor":      "preferences",
    "music":       "preferences",
    "terminal":    "preferences",
    "shell":       "preferences",
    "font":        "preferences",
    "theme":       "preferences",
    "language":    "preferences",
    "ide":         "preferences",
    "player":      "preferences",
    # Locations
    "folder":      "locations",
    "directory":   "locations",
    "path":        "locations",
    "dir":         "locations",
    "workspace":   "locations",
    "project":     "locations",
    "download":    "locations",
    "desktop":     "locations",
    "documents":   "locations",
}

# ── Smart canonical key mapping ────────────────────────────────────────────────
# Maps user-spoken key phrases to normalised storage keys.
# Allows "my editor", "editor", "text editor" → all store as "favorite_editor".
_KEY_CANONICAL: Dict[str, str] = {
    # Browser variants
    "browser":          "favorite_browser",
    "my browser":       "favorite_browser",
    "web browser":      "favorite_browser",
    "internet browser": "favorite_browser",
    "browsing":         "favorite_browser",
    # Editor variants
    "editor":           "favorite_editor",
    "my editor":        "favorite_editor",
    "text editor":      "favorite_editor",
    "code editor":      "favorite_editor",
    # IDE
    "ide":              "favorite_ide",
    "my ide":           "favorite_ide",
    # Music
    "music app":        "preferred_music_app",
    "my music app":     "preferred_music_app",
    "music player":     "preferred_music_app",
    "music":            "preferred_music_app",
    # Terminal
    "terminal":         "favorite_terminal",
    "my terminal":      "favorite_terminal",
    "shell":            "favorite_terminal",
    # Player
    "media player":     "preferred_media_player",
    "video player":     "preferred_media_player",
}

# ── App name normalisation ─────────────────────────────────────────────────────
# Ensures that "VS Code", "vscode", "Visual Studio Code" all store as "code".
_APP_CANONICAL: Dict[str, str] = {
    "visual studio code": "code",
    "vs code":            "code",
    "vscode":             "code",
    "google chrome":      "chrome",
    "microsoft edge":     "msedge",
    "ms edge":            "msedge",
    "windows terminal":   "wt",
    "notepad plusplus":   "notepad++",
    "pycharm community":  "pycharm",
    "pycharm professional": "pycharm",
}


# ══════════════════════════════════════════════════════════════════════════════
# MemoryEngine
# ══════════════════════════════════════════════════════════════════════════════

class MemoryEngine:
    """
    Persistent long-term memory for ORBIT.

    Usage
    -----
        from core.memory_engine import MemoryEngine
        memory = MemoryEngine()

        memory.remember("favorite_browser", "chrome")
        memory.remember("coding_folder", "D:/Projects", category="locations")
        print(memory.recall("coding_folder"))   # → "D:/Projects"
        memory.forget("coding_folder")
        print(memory.list_memories())

        # NLP auto-extraction
        memory.extract_and_store("remember that my coding folder is D:/Projects")
        memory.extract_and_store("my editor is vscode")

        # Alias resolution (used before planning)
        resolved = memory.resolve_alias("open my music app")

        # Behavioral tracking
        memory.record_behavior({"type": "app_launch", "name": "chrome"})
        memory.record_behavior({"type": "site_visit", "url": "https://github.com"})

        # Planning integration
        ctx = {}
        memory.inject_into_context(ctx)
        # ctx now contains {"favorite_browser": "chrome", ...}
    """

    # ── Category → key normalisation slugs ────────────────────────────────────
    _PREF_KEYS = frozenset({
        "favorite_browser", "browser", "preferred_browser",
        "favorite_editor", "editor", "preferred_editor",
        "favorite_music_app", "music_app", "preferred_music_app",
        "favorite_terminal", "terminal", "preferred_terminal",
        "favorite_ide", "ide",
    })
    _LOC_KEYS = frozenset({
        "coding_folder", "code_folder", "projects_folder",
        "downloads_folder", "download_folder",
        "work_folder", "workspace", "workspace_folder",
        "desktop_folder", "documents_folder", "home_folder",
        "music_folder", "videos_folder", "pictures_folder",
    })

    def __init__(
        self,
        memory_file: Optional[Path] = None,
        verbose: bool = False,
    ) -> None:
        """
        Args:
            memory_file: Override the default orbit/data/memory.json path.
            verbose:     Print [MEMORY] lines for every mutation.
        """
        self._file    = memory_file or _MEMORY_FILE
        self.verbose  = verbose
        self._data: Dict[str, Any] = {}
        self._load()

    # ══════════════════════════════════════════════════════════════════════════
    # Public API
    # ══════════════════════════════════════════════════════════════════════════

    # ── remember ──────────────────────────────────────────────────────────────

    def remember(
        self,
        key: str,
        value: str,
        category: Optional[str] = None,
        semantic_type: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Store a named fact persistently with automatic semantic type tagging.

        Args:
            key:           Normalised fact name, e.g. "coding_folder".
            value:         Fact value, e.g. "D:/Projects".
            category:      One of CATEGORIES. If omitted, auto-detected.
            semantic_type: Override auto-inferred semantic type. Must be one
                           of SEMANTIC_TYPES or None (auto-infer).

        Returns:
            (success: bool, message: str)
        """
        key   = self._normalise_key(key)
        value = value.strip()

        # Safety check
        blocked, reason = self._is_sensitive(key, value)
        if blocked:
            msg = f"[MEMORY] REJECTED sensitive memory attempt: {reason}"
            self._log(msg)
            return False, msg

        # Determine category
        cat = self._infer_category(key, category)

        # Infer semantic type if not explicitly provided
        if semantic_type is None or semantic_type not in SEMANTIC_TYPES:
            semantic_type = _infer_semantic_type(key, value)

        # Build rich entry (preserves backward-compat via _unwrap_value)
        entry: Any = {"value": value, "type": semantic_type}
        self._data[cat][key] = entry
        self._save()

        msg = (
            f"[MEMORY] Stored: {key} = {value!r}  "
            f"(category: {cat}, type: {semantic_type})"
        )
        self._log(msg)
        return True, msg

    # ── recall ────────────────────────────────────────────────────────────────

    def recall(self, key: str) -> Optional[str]:
        """
        Retrieve a stored fact by key (backward-compatible, plain string).

        Searches all categories (preferences first, then locations, aliases,
        custom) and returns the first match. Rich entries are transparently
        unwrapped — callers always receive a plain string.

        Returns:
            The stored value string, or None if not found.
        """
        key = self._normalise_key(key)
        for cat in ("preferences", "locations", "aliases", "custom"):
            raw = self._data.get(cat, {}).get(key)
            if raw is not None:
                return self._unwrap_value(raw)
        return None

    def recall_with_type(self, key: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Retrieve a stored fact AND its semantic type.

        Returns:
            (value, semantic_type) — both are None if the key is not found.
            semantic_type will be None for plain-string legacy entries.

        Example::
            val, sem = memory.recall_with_type("preferred_music_app")
            # val="apple music", sem="application"
        """
        key = self._normalise_key(key)
        for cat in ("preferences", "locations", "aliases", "custom"):
            raw = self._data.get(cat, {}).get(key)
            if raw is not None:
                if isinstance(raw, dict):
                    return raw.get("value"), raw.get("type")
                return str(raw), None
        return None, None

    # ── forget ────────────────────────────────────────────────────────────────

    def forget(self, key: str) -> Tuple[bool, str]:
        """
        Remove a stored fact.

        Returns:
            (found: bool, message: str)
        """
        key   = self._normalise_key(key)
        found = False
        for cat in CATEGORIES:
            if key in self._data.get(cat, {}):
                del self._data[cat][key]
                found = True

        if found:
            self._save()
            msg = f"[MEMORY] Forgot: {key}"
        else:
            msg = f"[MEMORY] No memory found for key: {key!r}"

        self._log(msg)
        return found, msg

    # ── list_memories ─────────────────────────────────────────────────────────

    def list_memories(self) -> Dict[str, Dict[str, Any]]:
        """
        Return all stored facts grouped by category.

        Returns:
            {
              "preferences": {"favorite_browser": "chrome"},
              "locations":   {"coding_folder": "D:/Projects"},
              "aliases":     {"my music": "spotify"},
              "behavior":    { ... },
              "custom":      {}
            }
        """
        def _unwrap_cat(cat_dict: Dict[str, Any]) -> Dict[str, str]:
            """Unwrap rich entries to plain strings for external callers."""
            return {
                k: self._unwrap_value(v)
                for k, v in cat_dict.items()
            }

        return {
            "preferences": _unwrap_cat(self._data.get("preferences", {})),
            "locations":   _unwrap_cat(self._data.get("locations",   {})),
            "aliases":     _unwrap_cat(self._data.get("aliases",     {})),
            "behavior":    dict(self._data.get("behavior",    {})),
            "custom":      _unwrap_cat(self._data.get("custom",      {})),
        }

    # ── record_behavior ───────────────────────────────────────────────────────

    def record_behavior(self, event: Dict[str, Any]) -> None:
        """
        Record a behavioral event to build usage patterns over time.

        Supported event types
        ---------------------
          {"type": "app_launch", "name": "chrome"}
          {"type": "site_visit", "url": "https://github.com"}
          {"type": "search",     "query": "AI agents"}

        Args:
            event: Dict with at least a "type" key.
        """
        behavior = self._data.setdefault("behavior", self._empty_behavior())
        etype    = event.get("type", "")

        if etype == "app_launch":
            name = str(event.get("name", "")).strip().lower()
            if name:
                launches = behavior.setdefault("app_launches", {})
                launches[name] = launches.get(name, 0) + 1

        elif etype == "site_visit":
            url = str(event.get("url", "")).strip()
            if url:
                domain = self._domain(url)
                visits = behavior.setdefault("site_visits", {})
                visits[domain] = visits.get(domain, 0) + 1

        elif etype == "search":
            query   = str(event.get("query", "")).strip()
            if query:
                searches = behavior.setdefault("recent_searches", [])
                if query in searches:
                    searches.remove(query)
                searches.insert(0, query)
                # Keep last 50
                behavior["recent_searches"] = searches[:50]

        else:
            log.debug("record_behavior: unknown event type %r", etype)
            return

        self._save()

    # ── get_preferences ───────────────────────────────────────────────────────

    def get_preferences(self) -> Dict[str, str]:
        """Return all stored preferences as a flat dict with plain string values."""
        return {
            k: self._unwrap_value(v)
            for k, v in self._data.get("preferences", {}).items()
        }

    # ── extract_and_store ─────────────────────────────────────────────────────

    def extract_and_store(self, text: str) -> Optional[Tuple[bool, str]]:
        """
        Detect memory patterns in natural-language text and store them.

        Returns:
            (success, message) tuple if a memory pattern was found,
            None if no pattern matched (so the caller can fall through
            to normal command execution).
        """
        text = text.strip()

        for pattern, kg, vg, cat_hint in _NLP_PATTERNS:
            m = pattern.fullmatch(text) or pattern.search(text)
            if m:
                try:
                    raw_key = m.group(kg).strip()
                    raw_val = m.group(vg).strip()
                except IndexError:
                    continue

                if not raw_key or not raw_val:
                    continue

                # Skip generic filler words as keys
                if raw_key.lower() in ("that", "it", "this", "the", "a", "an"):
                    continue

                # Apply canonical key mapping BEFORE normalising
                # ("my editor" → "favorite_editor", "browsing" → "favorite_browser")
                canonical_key = _KEY_CANONICAL.get(raw_key.strip().lower())
                if canonical_key:
                    self._log(
                        f"[MEMORY] Smart key mapping: {raw_key!r} → {canonical_key!r}"
                    )
                    raw_key = canonical_key

                # Normalise key
                key = self._normalise_key(raw_key)

                # Apply app value normalisation
                # ("VS Code", "vscode", "Visual Studio Code" → "code")
                normalised_val = _APP_CANONICAL.get(raw_val.strip().lower())
                if normalised_val:
                    self._log(
                        f"[MEMORY] App normalisation: {raw_val!r} → {normalised_val!r}"
                    )
                    raw_val = normalised_val

                cat = self._infer_category(key, cat_hint)
                return self.remember(key, raw_val, category=cat)

        return None

    # ── resolve_alias ─────────────────────────────────────────────────────────

    def resolve_alias(self, text: str) -> Tuple[str, Optional[str]]:
        """
        Replace alias tokens inside *text* with their stored values and return
        the inferred semantic type of the first resolved alias / location.

        Returns:
            (resolved_text, semantic_type_or_None)

        Example::
            memory.remember("my music app", "apple music",
                            category="aliases", semantic_type="application")
            text, sem = memory.resolve_alias("open my music app")
            # text="open apple music", sem="application"

        Also resolves preferences:
            memory.remember("preferred_music_app", "apple music")
            text, sem = memory.resolve_alias("open my music app")
            # sem="application" (inferred at store time)

        Also resolves location references::
            memory.remember("coding_folder", "D:/Projects", category="locations")
            text, sem = memory.resolve_alias("open my coding folder")
            # text="open D:/Projects", sem="filesystem_path"
        """
        result   = text
        sem_type: Optional[str] = None

        # ── 1. Resolve explicit aliases ───────────────────────────────────────
        for alias_key, raw_target in self._data.get("aliases", {}).items():
            target     = self._unwrap_value(raw_target)
            entry_type = raw_target.get("type") if isinstance(raw_target, dict) else None

            human_form = alias_key.replace("_", " ")   # "my_music" → "my music"
            for form in (human_form, alias_key):
                if form.lower() in result.lower():
                    result = re.sub(
                        re.escape(form), target, result, flags=re.IGNORECASE
                    )
                    if sem_type is None:
                        sem_type = entry_type or _infer_semantic_type(alias_key, target)
                        self._log(
                            f"[MEMORY] Resolved alias {form!r} → {target!r}  "
                            f"(type: {sem_type})"
                        )
                    break

        # ── 2. Resolve preference keys (e.g. "my music app" → preferred_music_app) ─
        for key, raw in self._data.get("preferences", {}).items():
            val        = self._unwrap_value(raw)
            entry_type = raw.get("type") if isinstance(raw, dict) else None
            human_key  = key.replace("_", " ")

            # Build possible natural-language forms of this preference
            # e.g. "preferred_music_app" → "music app", "preferred music app"
            stripped = re.sub(
                r"^(favorite_?|preferred_?|my_?)", "", human_key
            ).strip()
            for form in (human_key, stripped, key):
                if not form:
                    continue
                pattern = rf"\bmy\s+{re.escape(form)}\b"
                if re.search(pattern, result, flags=re.IGNORECASE):
                    result = re.sub(pattern, val, result, flags=re.IGNORECASE)
                    if sem_type is None:
                        sem_type = entry_type or _infer_semantic_type(key, val)
                        self._log(
                            f"[MEMORY] Resolved preference 'my {form}' → {val!r}  "
                            f"(type: {sem_type})"
                        )
                    break

        # ── 3. Resolve location references (e.g. "my coding folder") ──────────
        for key, raw_path in self._data.get("locations", {}).items():
            path       = self._unwrap_value(raw_path)
            entry_type = raw_path.get("type") if isinstance(raw_path, dict) else None
            human      = key.replace("_", " ")

            for form in (human, key):
                pattern = rf"\bmy\s+{re.escape(form)}\b"
                if re.search(pattern, result, flags=re.IGNORECASE):
                    result = re.sub(pattern, path, result, flags=re.IGNORECASE)
                    if sem_type is None:
                        sem_type = entry_type or _infer_semantic_type(key, path)
                        self._log(
                            f"[MEMORY] Resolved location 'my {form}' → {path!r}  "
                            f"(type: {sem_type})"
                        )
                    break

        return result, sem_type

    # ── inject_into_context ───────────────────────────────────────────────────

    def inject_into_context(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """
        Merge stored preferences and locations into a planner context dict.

        For each key, this injects BOTH the plain value AND a parallel
        ``{key}__type`` key carrying the semantic type so the AgentPlanner
        can route execution correctly without re-classifying the raw string.

        Example context after injection::

            context["preferred_music_app"]       = "apple music"
            context["preferred_music_app__type"] = "application"
            context["coding_folder"]             = "D:/Projects"
            context["coding_folder__type"]       = "filesystem_path"

        Args:
            context: The dict returned by ContextEngine.snapshot() (modified
                     in-place and also returned).

        Returns:
            The augmented context dict.
        """
        for cat in ("preferences", "locations"):
            for key, raw in self._data.get(cat, {}).items():
                val      = self._unwrap_value(raw)
                sem_type = raw.get("type") if isinstance(raw, dict) else None
                context.setdefault(key, val)
                if sem_type:
                    context.setdefault(f"{key}__type", sem_type)
        return context

    # ── top_apps / top_sites helpers ──────────────────────────────────────────

    def top_apps(self, n: int = 5) -> List[Tuple[str, int]]:
        """Return top-n most frequently launched apps [(name, count), …]."""
        launches = self._data.get("behavior", {}).get("app_launches", {})
        return sorted(launches.items(), key=lambda x: x[1], reverse=True)[:n]

    def top_sites(self, n: int = 5) -> List[Tuple[str, int]]:
        """Return top-n most frequently visited domains [(domain, count), …]."""
        visits = self._data.get("behavior", {}).get("site_visits", {})
        return sorted(visits.items(), key=lambda x: x[1], reverse=True)[:n]

    def recent_searches(self, n: int = 10) -> List[str]:
        """Return the n most recent search queries."""
        return self._data.get("behavior", {}).get("recent_searches", [])[:n]

    # ══════════════════════════════════════════════════════════════════════════
    # Persistence
    # ══════════════════════════════════════════════════════════════════════════

    def _load(self) -> None:
        """Load memory.json, initialising an empty store if needed."""
        self._data = self._empty_store()

        if not self._file.exists():
            self._save()   # create the file with canonical schema
            log.debug("memory: created new memory file at %s", self._file)
            return

        try:
            raw  = self._file.read_text(encoding="utf-8").strip()
            data = json.loads(raw) if raw else {}

            # Validate top-level structure
            if not isinstance(data, dict):
                raise ValueError("Memory file is not a JSON object")

            # Migrate / fill missing keys from the canonical schema
            store = self._empty_store()
            for cat in CATEGORIES:
                if isinstance(data.get(cat), dict):
                    store[cat] = data[cat]

            # Migrate legacy formats ({"history":[], "notes":{}})
            if "notes" in data and isinstance(data["notes"], dict):
                store["custom"].update(data["notes"])

            store["version"] = _SCHEMA_VERSION
            self._data = store
            log.debug("memory: loaded %d keys from %s", self._total_keys(), self._file)

        except (json.JSONDecodeError, ValueError, OSError) as exc:
            log.warning(
                "memory: corrupt/unreadable file (%s) — resetting to empty store.", exc
            )
            self._data = self._empty_store()
            self._save()   # overwrite the corrupt file

    def _save(self) -> None:
        """Atomically persist _data to memory.json."""
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._data["version"]   = _SCHEMA_VERSION
            self._data["_saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self._file.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            log.debug("memory: saved → %s", self._file)
        except OSError as exc:
            log.error("memory: could not save to %s — %s", self._file, exc)

    # ══════════════════════════════════════════════════════════════════════════
    # Internal helpers
    # ══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _empty_store() -> Dict[str, Any]:
        return {
            "version":     _SCHEMA_VERSION,
            "preferences": {},
            "locations":   {},
            "aliases":     {},
            "behavior":    {
                "app_launches":    {},
                "site_visits":     {},
                "recent_searches": [],
            },
            "custom": {},
        }

    @staticmethod
    def _empty_behavior() -> Dict[str, Any]:
        return {
            "app_launches":    {},
            "site_visits":     {},
            "recent_searches": [],
        }

    @staticmethod
    def _normalise_key(key: str) -> str:
        """Lower-case, strip, replace spaces/hyphens with underscores."""
        return re.sub(r"[\s\-]+", "_", key.strip().lower())

    @staticmethod
    def _unwrap_value(raw: Any) -> str:
        """
        Safely extract a plain string from either a legacy bare string or a
        rich semantic entry dict ``{"value": ..., "type": ...}``.

        This is the single point of backward-compatibility for all reads.
        """
        if isinstance(raw, dict):
            return str(raw.get("value", ""))
        return str(raw)

    @staticmethod
    def _is_sensitive(key: str, value: str) -> Tuple[bool, str]:
        """
        Return (True, reason) if the key or value looks sensitive,
        (False, "") otherwise.
        """
        combined = (key + " " + value).lower()
        for term in _BLOCKED_TERMS:
            if term in combined:
                return True, f"blocked term {term!r} found in key/value"
        return False, ""

    def _infer_category(
        self, key: str, hint: Optional[str] = None
    ) -> str:
        """
        Determine which category a key belongs to.

        Priority:
          1. Explicit `hint` (if valid)
          2. Exact match in _PREF_KEYS / _LOC_KEYS
          3. Keyword scan in key using _CAT_HINTS
          4. Default → "custom"
        """
        if hint and hint in CATEGORIES:
            return hint

        if key in self._PREF_KEYS:
            return "preferences"
        if key in self._LOC_KEYS:
            return "locations"

        for keyword, cat in _CAT_HINTS.items():
            if keyword in key:
                return cat

        return "custom"

    def _total_keys(self) -> int:
        """Count user-defined memory keys (excludes behavior sub-structure)."""
        total = 0
        for cat in ("preferences", "locations", "aliases", "custom"):
            section = self._data.get(cat, {})
            if isinstance(section, dict):
                total += len(section)
        return total

    @staticmethod
    def _domain(url: str) -> str:
        """Extract the domain name from a URL string."""
        url = re.sub(r"^https?://", "", url)
        url = url.split("/")[0]
        url = re.sub(r"^www\.", "", url)
        return url.lower()

    def _log(self, msg: str) -> None:
        """Print and log a memory mutation message."""
        if self.verbose:
            print(msg)
        log.info(msg)

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        return (
            f"<MemoryEngine file={self._file.name!r} "
            f"keys={self._total_keys()} "
            f"verbose={self.verbose}>"
        )
