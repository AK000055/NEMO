"""
ORBIT — core/context_engine.py
================================
Short-term session memory for the ORBIT AI assistant.

Responsibilities
----------------
  * Track the last opened app, website, active browser URL.
  * Maintain rolling history of searches, workflows, and results.
  * Resolve natural-language references ("there", "it", "that site",
    "my profile", "last app", …) so chained commands work seamlessly.
  * Optionally persist the session to a JSON snapshot file.

Architecture notes
------------------
  * Pure in-memory state — no external database required.
  * JSON persistence is optional and off by default.
  * Designed to be swapped for a vector-DB or LLM memory layer later
    by changing only this file.
  * Thread-safe for single-threaded CLI use; add a threading.Lock if
    a concurrent front-end is added later.

Integration points
------------------
  ORBITRuntime (main.py)
    ├── context.resolve_references(raw_command)   ← before parsing
    ├── context.update_from_workflow(workflow)     ← after parse
    └── context.update_from_result(result)        ← after execution

  NLPWorkflowParser
    └── parse(command, context=ctx)               ← optional hint

CLI commands (handled in main.py)
  history       — full session history
  context       — current context snapshot
  context clear — wipe session state

Reference resolution examples
------------------------------
  "open youtube"
  "search DBMS tutorial there"        → 'there' = https://youtube.com

  "open github"
  "open my profile"                   → resolves to https://github.com/<user>
                                        or navigates to profile on last site

  "open chrome"
  "search AI agents"                  → normal search (no reference needed)

  "open github"
  "search orbit"                      → google_search or site-scoped search
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

# ── Logger ────────────────────────────────────────────────────────────────────
log = logging.getLogger("orbit.context")

# ── Constants ─────────────────────────────────────────────────────────────────
_MAX_RECENT     = 20      # max items in rolling history lists
_MAX_HISTORY    = 100     # max full session history entries
_SESSION_FILE   = Path(__file__).resolve().parent.parent / "data" / "session.json"

# ── Profile URL patterns — maps site domain → profile page pattern ─────────
# When "open my profile" is used after visiting a known site, we build a URL.
_PROFILE_MAP: Dict[str, str] = {
    "github.com":        "https://github.com/{user}",
    "linkedin.com":      "https://linkedin.com/in/{user}",
    "twitter.com":       "https://twitter.com/{user}",
    "instagram.com":     "https://instagram.com/{user}",
    "reddit.com":        "https://reddit.com/user/{user}",
    "stackoverflow.com": "https://stackoverflow.com/users",
    "youtube.com":       "https://youtube.com/channel/me",
}

# ── Reference tokens ─────────────────────────────────────────────────────────
# Maps regex patterns → context slot they refer to.
# Checked in order; first match wins.
_REF_PATTERNS: List[tuple[str, str]] = [
    # Profile references — checked before generic website references
    (r"\b(my\s+profile|my\s+account|my\s+page|my\s+channel)\b",  "profile"),

    # Website references
    (r"\b(there|that\s+site|that\s+website|that\s+page|the\s+same\s+site)\b", "last_website"),
    (r"\b(that\s+url|the\s+url|the\s+link)\b",                                "last_website"),

    # App references
    (r"\b(that\s+app|the\s+app|last\s+app|the\s+same\s+app)\b",              "last_app"),

    # Search references
    (r"\b(that\s+search|the\s+search|same\s+search)\b",                       "last_search"),

    # Generic "it" — resolved to last_website first, then last_app
    (r"\bit\b",                                                                "last_any"),
]


# ══════════════════════════════════════════════════════════════════════════════
class ContextEngine:
    """
    Short-term session memory for ORBIT.

    Usage
    -----
        ctx = ContextEngine(debug=True)

        # Before parsing — resolve pronouns / references
        resolved = ctx.resolve_references("search DBMS tutorial there")

        # After parsing — extract context from the workflow
        ctx.update_from_workflow(workflow)

        # After execution — record result and update browser state
        ctx.update_from_result(result)

        # Inspect
        print(ctx.get_last_website())
        print(ctx.get_last_app())
        print(ctx.get_recent_searches())
    """

    def __init__(
        self,
        debug: bool = False,
        persist: bool = False,
        session_file: Optional[Path] = None,
    ) -> None:
        """
        Args:
            debug:        Emit debug-level log lines for every update.
            persist:      Load/save session state to a JSON file.
            session_file: Override default session file path.
        """
        self.debug        = debug
        self.persist      = persist
        self._session_file = session_file or _SESSION_FILE

        if debug:
            logging.basicConfig(
                level=logging.DEBUG,
                format="[CONTEXT] %(levelname)s  %(message)s",
            )

        # ── Core context slots ────────────────────────────────────────────
        self._last_app:     Optional[str] = None   # e.g. "notepad"
        self._last_website: Optional[str] = None   # e.g. "https://github.com"
        self._last_search:  Optional[str] = None   # e.g. "AI news"
        self._active_browser_url: Optional[str] = None

        # ── Profile hint — set when user visits a profile-aware site ──────
        # Stores a best-guess profile URL for the active site.
        self._profile_url: Optional[str] = None

        # ── Rolling history queues ────────────────────────────────────────
        self._recent_searches:  Deque[str]            = deque(maxlen=_MAX_RECENT)
        self._recent_workflows: Deque[List[Dict]]     = deque(maxlen=_MAX_RECENT)
        self._recent_results:   Deque[Dict[str, Any]] = deque(maxlen=_MAX_RECENT)

        # ── Full session history ──────────────────────────────────────────
        self._history: Deque[Dict[str, Any]] = deque(maxlen=_MAX_HISTORY)

        if persist:
            self._load_session()

    # ══════════════════════════════════════════════════════════════════════════
    # Update methods
    # ══════════════════════════════════════════════════════════════════════════

    def update_from_workflow(self, workflow: List[Dict[str, Any]]) -> None:
        """
        Scan a parsed workflow and extract context hints.
        Call this AFTER NLPWorkflowParser.parse() and BEFORE execution.

        Args:
            workflow: List of step dicts from NLPWorkflowParser.
        """
        for step in workflow:
            module = step.get("module", "")
            action = step.get("action", "")
            params = step.get("params", {})

            if module == "browser":
                if action in ("open_website", "navigate"):
                    url = params.get("url", "")
                    if url:
                        self._last_website = url
                        self._active_browser_url = url
                        self._update_profile_url(url)
                        log.debug("last_website ← %s", url)

                elif action == "google_search":
                    q = params.get("query", "")
                    if q:
                        self._last_search = q
                        self._recent_searches.appendleft(q)
                        log.debug("last_search ← %r", q)

                elif action == "youtube_search":
                    q = params.get("query", "")
                    if q:
                        self._last_search = q
                        self._recent_searches.appendleft(q)
                        self._last_website = "https://youtube.com"
                        self._active_browser_url = self._last_website
                        self._update_profile_url(self._last_website)
                        log.debug("last_search (youtube) ← %r", q)

                elif action == "open_chatgpt":
                    self._last_website = "https://chat.openai.com"
                    self._active_browser_url = self._last_website
                    self._update_profile_url(self._last_website)

                elif action == "open_gmail":
                    self._last_website = "https://mail.google.com"
                    self._active_browser_url = self._last_website
                    self._update_profile_url(self._last_website)

            elif module == "system":
                if action == "open_application":
                    app = params.get("app_name", "")
                    if app:
                        self._last_app = app
                        log.debug("last_app ← %r", app)

        self._recent_workflows.appendleft(workflow)
        log.debug("workflow recorded (%d steps)", len(workflow))

    def update_from_result(self, result: Dict[str, Any]) -> None:
        """
        Record an execution result and update the active browser URL if
        the engine reported a successful navigation.

        Args:
            result: TaskAutomationEngine.run() return value.
        """
        self._recent_results.appendleft(result)

        # Extract URLs from step results where execution succeeded
        for step_result in result.get("results", []):
            if step_result.get("status") == "success":
                inner = step_result.get("result", {})
                if isinstance(inner, dict):
                    url = inner.get("url")
                    if url:
                        self._active_browser_url = url
                        self._update_profile_url(url)
                        log.debug("active_browser_url ← %s (from result)", url)

        # Record in full history
        entry: Dict[str, Any] = {
            "timestamp": time.time(),
            "command":   result.get("command", ""),
            "status":    result.get("status",  "unknown"),
            "steps":     result.get("steps_total",  0),
            "elapsed":   result.get("elapsed_s", 0.0),
        }
        self._history.appendleft(entry)
        log.debug("history entry recorded: %s", entry["command"][:50])

        if self.persist:
            self._save_session()

    def update_context(
        self,
        *,
        last_app:     Optional[str] = None,
        last_website: Optional[str] = None,
        last_search:  Optional[str] = None,
        active_url:   Optional[str] = None,
        profile_url:  Optional[str] = None,
    ) -> None:
        """
        Manually set individual context slots.

        All keyword arguments are optional — only provided values are updated.
        """
        if last_app is not None:
            self._last_app = last_app
            log.debug("manual update: last_app ← %r", last_app)
        if last_website is not None:
            self._last_website = last_website
            self._update_profile_url(last_website)
            log.debug("manual update: last_website ← %r", last_website)
        if last_search is not None:
            self._last_search = last_search
            self._recent_searches.appendleft(last_search)
            log.debug("manual update: last_search ← %r", last_search)
        if active_url is not None:
            self._active_browser_url = active_url
            self._update_profile_url(active_url)
            log.debug("manual update: active_browser_url ← %r", active_url)
        if profile_url is not None:
            self._profile_url = profile_url
            log.debug("manual update: profile_url ← %r", profile_url)

    # ══════════════════════════════════════════════════════════════════════════
    # Getters
    # ══════════════════════════════════════════════════════════════════════════

    def get_last_app(self) -> Optional[str]:
        """Return the most recently launched application name."""
        return self._last_app

    def get_last_website(self) -> Optional[str]:
        """Return the most recently opened website URL."""
        return self._last_website

    def get_recent_search(self) -> Optional[str]:
        """Return the most recent search query."""
        return self._last_search

    def get_recent_searches(self, n: int = 5) -> List[str]:
        """Return the *n* most recent search queries (newest first)."""
        return list(self._recent_searches)[:n]

    def get_active_browser(self) -> Optional[str]:
        """Return the URL currently active in the browser session."""
        return self._active_browser_url

    def get_profile_url(self) -> Optional[str]:
        """Return the best-guess profile URL for the currently active site."""
        return self._profile_url

    def get_recent_workflows(self, n: int = 5) -> List[List[Dict]]:
        """Return the *n* most recent parsed workflows (newest first)."""
        return list(self._recent_workflows)[:n]

    def get_recent_results(self, n: int = 5) -> List[Dict[str, Any]]:
        """Return the *n* most recent execution results (newest first)."""
        return list(self._recent_results)[:n]

    def get_history(self, n: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Return session history entries (newest first).

        Args:
            n: Max entries to return. None → all entries.
        """
        hist = list(self._history)
        return hist[:n] if n is not None else hist

    def snapshot(self) -> Dict[str, Any]:
        """Return a plain-dict snapshot of the current context state."""
        return {
            "last_app":           self._last_app,
            "last_website":       self._last_website,
            "last_search":        self._last_search,
            "active_browser_url": self._active_browser_url,
            "profile_url":        self._profile_url,
            "recent_searches":    list(self._recent_searches),
            "history_count":      len(self._history),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # Reference resolution
    # ══════════════════════════════════════════════════════════════════════════

    def resolve_references(self, text: str) -> str:
        """
        Replace natural-language references with concrete values from context.

        Supported references
        --------------------
        "there" / "that site" / "that website" / "that page"
            → replaced with the last opened website URL

        "that app" / "the app" / "last app"
            → replaced with the last opened application name

        "that search" / "the search"
            → replaced with the last search query

        "my profile" / "my account" / "my page" / "my channel"
            → replaced with the profile URL for the active site,
              e.g. https://github.com/me  (placeholder when username unknown)

        "it"
            → replaced with last_website if set, else last_app

        Args:
            text: Raw user input string.

        Returns:
            Text with references substituted.  If no context is available
            for a reference the original token is kept unchanged.
        """
        resolved = text
        changed  = False

        for pattern, slot in _REF_PATTERNS:
            if not re.search(pattern, resolved, flags=re.IGNORECASE):
                continue

            replacement = self._resolve_slot(slot)
            if replacement is None:
                log.debug("reference %r → no context available for slot %r", pattern, slot)
                continue

            new_text = re.sub(pattern, replacement, resolved, flags=re.IGNORECASE)
            if new_text != resolved:
                log.debug("resolved %r → %r (slot=%s)", resolved, new_text, slot)
                resolved = new_text
                changed  = True

        if changed:
            log.debug("final resolved text: %r", resolved)

        return resolved

    def _resolve_slot(self, slot: str) -> Optional[str]:
        """Return the context value for the given slot name."""
        if slot == "last_website":
            return self._last_website
        if slot == "last_app":
            return self._last_app
        if slot == "last_search":
            return self._last_search
        if slot == "last_any":
            # "it" — prefer website, fall back to app
            return self._last_website or self._last_app
        if slot == "profile":
            # "my profile" — use computed profile URL or build a fallback
            return self._profile_url or self._build_profile_fallback()
        return None

    def _update_profile_url(self, url: str) -> None:
        """
        Given a newly-visited URL, compute the best-guess profile URL
        for that site and store it in self._profile_url.
        """
        if not url:
            return
        for domain, pattern in _PROFILE_MAP.items():
            if domain in url:
                # Use a generic placeholder — could be replaced by
                # a user-settings lookup in a future version
                self._profile_url = pattern.format(user="me")
                log.debug("profile_url ← %s", self._profile_url)
                return
        # If not a known profile-aware site, clear the profile hint
        self._profile_url = None

    def _build_profile_fallback(self) -> Optional[str]:
        """
        Build a rough profile URL from last_website when no explicit
        profile URL is known.  Returns None if no website is set.
        """
        if not self._last_website:
            return None
        return self._last_website.rstrip("/") + "/me"

    # ══════════════════════════════════════════════════════════════════════════
    # Session management
    # ══════════════════════════════════════════════════════════════════════════

    def clear_context(self) -> None:
        """Reset all context slots and history (keeps the session file)."""
        self._last_app            = None
        self._last_website        = None
        self._last_search         = None
        self._active_browser_url  = None
        self._profile_url         = None
        self._recent_searches.clear()
        self._recent_workflows.clear()
        self._recent_results.clear()
        self._history.clear()
        log.debug("context cleared")

    def _save_session(self) -> None:
        """Persist core context slots to the session JSON file."""
        try:
            self._session_file.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "last_app":           self._last_app,
                "last_website":       self._last_website,
                "last_search":        self._last_search,
                "active_browser_url": self._active_browser_url,
                "profile_url":        self._profile_url,
                "recent_searches":    list(self._recent_searches),
            }
            self._session_file.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            log.debug("session saved → %s", self._session_file)
        except Exception as exc:
            log.warning("Could not save session: %s", exc)

    def _load_session(self) -> None:
        """Restore context slots from a previous session JSON file."""
        if not self._session_file.exists():
            return
        try:
            data = json.loads(self._session_file.read_text(encoding="utf-8"))
            self._last_app            = data.get("last_app")
            self._last_website        = data.get("last_website")
            self._last_search         = data.get("last_search")
            self._active_browser_url  = data.get("active_browser_url")
            self._profile_url         = data.get("profile_url")
            for q in reversed(data.get("recent_searches", [])):
                self._recent_searches.appendleft(q)
            log.debug("session restored from %s", self._session_file)
        except Exception as exc:
            log.warning("Could not load session: %s", exc)

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        return (
            f"<ContextEngine "
            f"app={self._last_app!r} "
            f"site={self._last_website!r} "
            f"search={self._last_search!r} "
            f"history={len(self._history)}>"
        )
