"""
ORBIT — modules/browser_automation.py
=======================================
Production-quality browser automation engine built on Playwright.

Persistent Chrome profile support
-----------------------------------
ORBIT launches Chrome (not bare Chromium) using a *dedicated* persistent
profile stored at:

    orbit/data/chrome_profile/

This means cookies, logins, extensions and bookmarks survive between ORBIT
sessions.  The user's personal Chrome profile is never touched.

On the very first launch the browser opens normally — the user can log into
Gmail, YouTube etc. and those sessions persist permanently.

Fallback behaviour
------------------
If Chrome is not installed, or if ``launch_persistent_context`` fails for
any reason, ORBIT falls back gracefully to a plain Chromium session
(temporary, no saved data).  A clear warning is printed but execution
continues uninterrupted.

Public API (unchanged from v1)
-------------------------------
    BrowserAutomation          — main class, one instance per ORBIT session
        .open_website(url)     — navigate active tab to any URL
        .navigate(url)         — alias for open_website
        .google_search(query)  — open Google and search
        .youtube_search(query) — open YouTube and search
        .open_chatgpt()        — open ChatGPT in active tab
        .open_gmail()          — open Gmail in active tab
        .new_tab(url)          — open a new browser tab (optional URL)
        .close_tab()           — close the active tab
        .close_browser()       — full clean shutdown
        .status()              — return session state as dict

Design notes
------------
    - ``launch_persistent_context`` is used when Chrome is available.
      It returns a *BrowserContext* directly (no separate Browser object).
    - The active "page" is always the most recently focused tab.
    - All public methods return {status: "success"|"error", message: str}.
    - Safe __del__ / atexit hook ensures browser is never left as a zombie.
    - ``from __future__ import annotations`` defers annotation evaluation,
      so type hints are safe even when Playwright is not installed.

CLI demo:
    python modules/browser_automation.py

    > open https://github.com
    > google python asyncio tutorial
    > youtube lo-fi music
    > chatgpt
    > gmail
    > newtab https://news.ycombinator.com
    > status
    > quit
"""
# ── MUST be the first statement after the module docstring ───────────────────
from __future__ import annotations

import atexit
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlparse

# ── Playwright import guard ───────────────────────────────────────────────────
# All Playwright symbols are imported inside a single try/except so that the
# module can be imported safely even when Playwright is not installed.
try:
    from playwright.sync_api import (
        BrowserContext,
        Page,
        Playwright,
        TimeoutError as PWTimeoutError,
        sync_playwright,
    )
    _PLAYWRIGHT_AVAILABLE = True
except ImportError:
    BrowserContext  = None   # type: ignore[assignment,misc]
    Page            = None   # type: ignore[assignment,misc]
    Playwright      = None   # type: ignore[assignment,misc]
    PWTimeoutError  = Exception
    sync_playwright = None   # type: ignore[assignment]
    _PLAYWRIGHT_AVAILABLE = False

# ── Type alias ────────────────────────────────────────────────────────────────
Result = Dict[str, Any]

# ── Constants ─────────────────────────────────────────────────────────────────
_DEFAULT_TIMEOUT    = 30_000   # ms — page navigation timeout
_RETRY_ATTEMPTS     = 2        # retries on navigation failure
_GOOGLE_SEARCH_URL  = "https://www.google.com/search?q={}"
_YOUTUBE_SEARCH_URL = "https://www.youtube.com/results?search_query={}"
_CHATGPT_URL        = "https://chat.openai.com"
_GMAIL_URL          = "https://mail.google.com"

# ── Chrome executable search order (Windows) ──────────────────────────────────
_CHROME_CANDIDATES: List[str] = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
]

# Persistent profile directory (relative to project root, created on demand)
_PROFILE_DIR_NAME = Path("data") / "chrome_profile"


# ── Module-level helpers ──────────────────────────────────────────────────────

def _ok(message: str, **extra: Any) -> Result:
    return {"status": "success", "message": message, **extra}


def _err(message: str, **extra: Any) -> Result:
    return {"status": "error", "message": message, **extra}


def _ensure_scheme(url: str) -> str:
    """Prepend https:// when the URL has no scheme."""
    parsed = urlparse(url)
    if not parsed.scheme:
        return "https://" + url
    return url


def _find_chrome() -> Optional[str]:
    """Return the path to the installed Chrome binary, or None."""
    for candidate in _CHROME_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


def _profile_path(project_root: Path) -> Path:
    """Return (and create) the persistent profile directory."""
    path = project_root / _PROFILE_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


# ─────────────────────────────────────────────────────────────────────────────
class BrowserAutomation:
    """
    Persistent Playwright browser session for ORBIT.

    Uses Chrome with a dedicated persistent profile so that logins, cookies,
    bookmarks and extensions survive between ORBIT sessions.

    Falls back to a plain Chromium temporary session if Chrome is unavailable.

    Usage (programmatic):
        browser = BrowserAutomation()
        browser.google_search("python tutorials")
        browser.new_tab("https://youtube.com")
        browser.close_browser()

    The browser launches on the FIRST action and stays open until
    close_browser() is called or the process exits.
    """

    def __init__(
        self,
        headless: bool = False,
        slow_mo: int = 0,
        timeout: int = _DEFAULT_TIMEOUT,
    ) -> None:
        """
        Args:
            headless: Run without a visible window (default False).
            slow_mo:  Add delay (ms) between Playwright actions for debugging.
            timeout:  Default page navigation timeout in milliseconds.
        """
        if not _PLAYWRIGHT_AVAILABLE:
            raise ImportError(
                "Playwright is not installed.\n"
                "Run:  pip install playwright\n"
                "Then: python -m playwright install chromium"
            )

        self._headless  = headless
        self._slow_mo   = slow_mo
        self._timeout   = timeout

        # Resolve project root (two levels up from this file)
        self._project_root: Path = Path(__file__).resolve().parent.parent

        # Session state
        self._pw:         Optional[Playwright]     = None
        # With persistent context, _context IS the top-level handle
        self._context:    Optional[BrowserContext] = None
        self._page:       Optional[Page]           = None   # active tab
        self._persistent: bool                     = False  # True = using Chrome profile

        atexit.register(self._safe_close)
        print("[BROWSER] BrowserAutomation initialised. Browser launches on first action.")

    # ── Session management ────────────────────────────────────────────────────

    def _ensure_session(self) -> None:
        """
        Launch the browser (persistent Chrome or fallback Chromium) and open
        an initial tab if not already running.
        """
        # If we already have a live context, just make sure the active page is valid
        if self._context is not None:
            try:
                pages = self._context.pages
                if self._page is None or self._page.is_closed():
                    self._page = self._context.new_page()
                    print("[BROWSER] Active tab was closed — opened a new one.")
                return
            except Exception:
                # Context died unexpectedly — fall through to re-launch
                self._safe_close()

        chrome_exe = _find_chrome()

        if chrome_exe:
            self._launch_persistent(chrome_exe)
        else:
            print("[BROWSER][WARN] Chrome not found — falling back to temporary Chromium.")
            self._launch_temporary()

    def _launch_persistent(self, chrome_exe: str) -> None:
        """
        Launch Chrome with a dedicated persistent user data directory so that
        cookies, logins and extensions persist across ORBIT sessions.
        """
        profile = _profile_path(self._project_root)
        print(f"[BROWSER] Using persistent Chrome profile")
        print(f"[BROWSER] Profile path: {profile}")
        print(f"[BROWSER] Chrome binary: {chrome_exe}")

        try:
            self._pw = sync_playwright().start()
            self._context = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                executable_path=chrome_exe,
                headless=self._headless,
                slow_mo=self._slow_mo,
                args=[
                    "--start-maximized",
                    "--no-default-browser-check",
                    "--no-first-run",
                    "--disable-default-apps",
                ],
                no_viewport=True,
                ignore_https_errors=False,
            )
            self._context.set_default_timeout(self._timeout)
            self._persistent = True

            # Reuse existing tab if the profile remembered one, else open fresh
            pages = self._context.pages
            if pages:
                self._page = pages[-1]
                print(f"[BROWSER] Reusing existing tab: {self._page.url}")
            else:
                self._page = self._context.new_page()

            print("[BROWSER] Persistent Chrome session ready.")

        except Exception as exc:
            print(f"[BROWSER][WARN] Persistent context failed ({exc}) — falling back to Chromium.")
            self._safe_close()
            self._launch_temporary()

    def _launch_temporary(self) -> None:
        """
        Launch a plain headless/headed Chromium with a temporary profile.
        This is the fallback path when Chrome is unavailable or persistence fails.
        """
        print("[BROWSER] Launching temporary Chromium session (no persistent profile)…")
        try:
            if self._pw is None:
                self._pw = sync_playwright().start()
            browser = self._pw.chromium.launch(
                headless=self._headless,
                slow_mo=self._slow_mo,
                args=["--start-maximized"],
            )
            # Store context the same way so the rest of the class is identical
            self._context = browser.new_context(viewport=None, no_viewport=True)
            self._context.set_default_timeout(self._timeout)
            self._page = self._context.new_page()
            self._persistent = False
            print("[BROWSER] Temporary Chromium session ready.")
        except Exception as exc:
            raise RuntimeError(f"[BROWSER] Could not launch any browser: {exc}") from exc

    def _active_page(self) -> Page:
        """Return the active Playwright Page, ensuring the session is alive."""
        self._ensure_session()
        assert self._page is not None, "Page must exist after _ensure_session()"
        return self._page

    def _safe_close(self) -> None:
        """Silent cleanup — called by atexit and __del__."""
        try:
            if self._context is not None:
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        finally:
            self._context   = None
            self._page      = None
            self._pw        = None
            self._persistent = False

    # ── Navigation primitive ──────────────────────────────────────────────────

    def _go(self, url: str, label: str, retries: int = _RETRY_ATTEMPTS) -> Result:
        """
        Navigate the active tab to *url* with automatic retry.

        Args:
            url:     Fully-qualified URL (scheme already applied).
            label:   Human-readable description for log messages.
            retries: How many additional attempts after the first failure.

        Returns:
            Result dict with status "success" or "error".
        """
        url = _ensure_scheme(url)
        last_error = ""

        for attempt in range(1, retries + 2):  # +1 for the initial attempt
            try:
                page = self._active_page()
                if attempt > 1:
                    print(f"[BROWSER] Retry {attempt}: Navigating to: {url}")
                else:
                    print(f"[BROWSER] Navigating to: {url}")

                page.goto(url, wait_until="domcontentloaded", timeout=self._timeout)
                print(f"[BROWSER] {label} — loaded OK")
                return _ok(label, url=url)

            except PWTimeoutError:
                last_error = f"Page timed out after {self._timeout // 1000}s: {url}"
                print(f"[BROWSER][TIMEOUT] {last_error} (attempt {attempt})")

            except Exception as exc:
                last_error = f"Navigation failed: {exc}"
                print(f"[BROWSER][ERROR] {last_error} (attempt {attempt})")

                # If the page/browser crashed, try to recover the session
                if "Target page, context or browser has been closed" in str(exc):
                    print("[BROWSER] Session lost — attempting recovery…")
                    self._safe_close()

            if attempt <= retries:
                time.sleep(1.5)  # brief pause before retry

        return _err(last_error, url=url)

    # ── Public API ────────────────────────────────────────────────────────────

    def open_website(self, url: str) -> Result:
        """
        Navigate the active tab to *url*.

        Args:
            url: Full URL or bare domain (e.g. 'github.com').
        """
        if not url or not url.strip():
            return _err("URL cannot be empty.")
        url = _ensure_scheme(url.strip())
        return self._go(url, f"Opened {url}")

    # Alias so TaskAutomationEngine can call either name
    navigate = open_website

    def google_search(self, query: str) -> Result:
        """
        Open Google search results for *query*.

        Args:
            query: Search terms, e.g. 'python asyncio tutorial'.
        """
        if not query or not query.strip():
            return _err("Search query cannot be empty.")
        query = query.strip()
        url   = _GOOGLE_SEARCH_URL.format(quote_plus(query))
        print(f"[BROWSER] Google search: {query!r}")
        return self._go(url, f"Google search: '{query}'")

    def youtube_search(self, query: str) -> Result:
        """
        Open YouTube search results for *query*.

        Args:
            query: Search terms, e.g. 'DBMS tutorial for beginners'.
        """
        if not query or not query.strip():
            return _err("Search query cannot be empty.")
        query = query.strip()
        url   = _YOUTUBE_SEARCH_URL.format(quote_plus(query))
        print(f"[BROWSER] YouTube search: {query!r}")
        return self._go(url, f"YouTube search: '{query}'")

    def open_chatgpt(self) -> Result:
        """Open ChatGPT in the active tab."""
        print("[BROWSER] Opening ChatGPT…")
        return self._go(_CHATGPT_URL, "Opened ChatGPT")

    def open_gmail(self) -> Result:
        """Open Gmail in the active tab."""
        print("[BROWSER] Opening Gmail…")
        return self._go(_GMAIL_URL, "Opened Gmail")

    def new_tab(self, url: Optional[str] = None) -> Result:
        """
        Open a new browser tab, optionally navigating to *url*.

        Args:
            url: Optional URL for the new tab.
        """
        try:
            self._ensure_session()
            assert self._context is not None
            self._page = self._context.new_page()
            print("[BROWSER] Opened new tab.")

            if url:
                url = _ensure_scheme(url.strip())
                return self._go(url, f"New tab — opened {url}")

            return _ok("New tab opened.")
        except Exception as exc:
            return _err(f"Failed to open new tab: {exc}")

    def close_tab(self) -> Result:
        """
        Close the currently active tab.
        If it is the last tab the browser context remains open with a blank tab.
        """
        try:
            self._ensure_session()
            assert self._context is not None
            pages = self._context.pages

            if not pages:
                return _err("No open tabs to close.")

            closing   = self._page
            remaining: List[Page] = [p for p in pages if p is not closing]

            if closing is not None:
                closing.close()
            print("[BROWSER] Closed active tab.")

            if remaining:
                self._page = remaining[-1]
                print(f"[BROWSER] Switched to tab: {self._page.url}")
                return _ok(f"Tab closed. Active tab: {self._page.url}")
            else:
                # Keep session alive — open a blank tab to preserve context
                self._page = self._context.new_page()
                print("[BROWSER] All tabs closed — opened blank tab to keep session.")
                return _ok("Last tab closed. Browser session still active.")

        except Exception as exc:
            return _err(f"Failed to close tab: {exc}")

    def close_browser(self) -> Result:
        """
        Fully shut down the browser and Playwright session.
        The next action will re-launch the browser automatically.
        """
        try:
            if self._context is None:
                return _ok("Browser was not running.")
            mode = "persistent Chrome" if self._persistent else "temporary Chromium"
            self._safe_close()
            print(f"[BROWSER] {mode} session closed.")
            return _ok("Browser closed successfully.")
        except Exception as exc:
            return _err(f"Error during browser shutdown: {exc}")

    def status(self) -> Result:
        """Return the current browser session state."""
        if self._context is None:
            return _ok(
                "Browser is not running.",
                running=False,
                persistent=False,
                tabs=0,
                active_url=None,
            )

        pages    = self._context.pages
        tab_urls = [p.url for p in pages]
        active   = (
            self._page.url
            if self._page is not None and not self._page.is_closed()
            else None
        )

        mode = "persistent Chrome" if self._persistent else "temporary Chromium"
        return _ok(
            f"Browser running ({mode}). {len(pages)} tab(s) open.",
            running=True,
            persistent=self._persistent,
            tabs=len(pages),
            active_url=active,
            all_tabs=tab_urls,
        )

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __del__(self) -> None:
        self._safe_close()

    def __repr__(self) -> str:
        running = self._context is not None
        tabs    = len(self._context.pages) if running and self._context else 0
        mode    = "persistent" if self._persistent else "temporary"
        return f"<BrowserAutomation running={running} mode={mode} tabs={tabs}>"


# ── Interactive CLI ───────────────────────────────────────────────────────────

_HELP = """
ORBIT Browser Automation — CLI Commands
-----------------------------------------
  open <url>           Navigate active tab to URL
  google <query>       Google search
  youtube <query>      YouTube search
  chatgpt              Open ChatGPT
  gmail                Open Gmail
  newtab [url]         Open new tab (optional URL)
  closetab             Close active tab
  status               Show browser session info
  close                Close browser
  help                 Show this message
  quit / exit / q      Exit CLI (browser closed on exit)
"""


def _run_cli() -> None:
    """Interactive CLI for testing browser automation directly."""
    print()
    print("+--------------------------------------------------+")
    print("|   ORBIT Browser Automation -- Interactive CLI     |")
    print("+--------------------------------------------------+")
    print("  Type 'help' for command list. Type 'quit' to exit.")
    print()

    bot = BrowserAutomation(headless=False)

    while True:
        try:
            raw = input("> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n[CLI] Interrupted — closing browser…")
            bot.close_browser()
            break

        if not raw:
            continue

        lower = raw.lower()

        if lower in ("quit", "exit", "q"):
            print("[CLI] Closing browser and exiting…")
            bot.close_browser()
            break

        if lower == "help":
            print(_HELP)
            continue

        parts = raw.split(maxsplit=1)
        cmd   = parts[0].lower()
        arg   = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("open", "navigate", "go"):
            if not arg:
                print("  Usage: open <url>")
                continue
            result = bot.open_website(arg)

        elif cmd == "google":
            if not arg:
                print("  Usage: google <query>")
                continue
            result = bot.google_search(arg)

        elif cmd in ("youtube", "yt"):
            if not arg:
                print("  Usage: youtube <query>")
                continue
            result = bot.youtube_search(arg)

        elif cmd in ("chatgpt", "gpt"):
            result = bot.open_chatgpt()

        elif cmd == "gmail":
            result = bot.open_gmail()

        elif cmd in ("newtab", "tab"):
            result = bot.new_tab(arg if arg else None)

        elif cmd in ("closetab", "close_tab"):
            result = bot.close_tab()

        elif cmd == "status":
            result = bot.status()
            # Pretty-print extra fields
            s_status = result.get("status", "error")
            icon     = "[+]" if s_status == "success" else "[x]"
            print(f"  {icon} {result.get('message', '')}")
            print(f"      Running    : {result.get('running')}")
            print(f"      Mode       : {'persistent Chrome' if result.get('persistent') else 'temporary Chromium'}")
            print(f"      Open tabs  : {result.get('tabs')}")
            print(f"      Active URL : {result.get('active_url')}")
            print()
            continue

        elif cmd in ("close", "closebrowser"):
            result = bot.close_browser()

        else:
            print(f"  Unknown command: {cmd!r}. Type 'help' for usage.")
            continue

        # Pretty-print result
        s_status = result.get("status", "error")
        message  = result.get("message", "")
        icon     = "[+]" if s_status == "success" else "[x]"
        print(f"  {icon} {message}")
        print()


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not _PLAYWRIGHT_AVAILABLE:
        print("[ERROR] Playwright is not installed.")
        print("  Run:  pip install playwright")
        print("  Then: python -m playwright install chromium")
        sys.exit(1)

    # Ensure project root is on sys.path when run directly
    import pathlib
    _root = str(pathlib.Path(__file__).resolve().parent.parent)
    if _root not in sys.path:
        sys.path.insert(0, _root)

    _run_cli()
