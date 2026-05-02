"""
ORBIT — modules/browser_automation.py
=======================================
Production-quality browser automation engine built on Playwright.

Provides:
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

Design decisions:
    - Chromium is launched ONCE per BrowserAutomation instance and reused
      across every command — no relaunch overhead between calls.
    - The active "page" is always the last tab in focus.
    - All public methods return {"status": "success"|"error", "message": str}.
    - Safe __del__ / atexit hook ensures browser is never left as a zombie.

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
from __future__ import annotations

import atexit
import sys
import time
from playwright.sync_api import sync_playwright
from typing import Any, Dict, Optional
from urllib.parse import quote_plus, urlparse


# ── Playwright import guard ───────────────────────────────────────────────────
try:
    from playwright.sync_api import (
        Browser,
        BrowserContext,
        Page,
        Playwright,
        TimeoutError as PWTimeoutError,
        sync_playwright,
    )
    _PLAYWRIGHT_AVAILABLE = True
except ImportError:
    _PLAYWRIGHT_AVAILABLE = False

# ── Type alias ────────────────────────────────────────────────────────────────
Result = Dict[str, Any]

# ── Constants ─────────────────────────────────────────────────────────────────
_DEFAULT_TIMEOUT   = 30_000          # ms — page navigation timeout
_GOOGLE_SEARCH_URL = "https://www.google.com/search?q={}"
_YOUTUBE_SEARCH_URL = "https://www.youtube.com/results?search_query={}"
_CHATGPT_URL       = "https://chat.openai.com"
_GMAIL_URL         = "https://mail.google.com"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ok(message: str, **extra: Any) -> Result:
    return {"status": "success", "message": message, **extra}


def _err(message: str, **extra: Any) -> Result:
    return {"status": "error", "message": message, **extra}


def _ensure_scheme(url: str) -> str:
    """Add https:// if the URL has no scheme."""
    parsed = urlparse(url)
    if not parsed.scheme:
        return "https://" + url
    return url


# ─────────────────────────────────────────────────────────────────────────────
class BrowserAutomation:
    """
    Persistent Playwright browser session for ORBIT.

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
            headless:  Run browser without a visible window (default False).
            slow_mo:   Add delay (ms) between Playwright actions — useful for
                       debugging. 0 = no delay.
            timeout:   Default navigation timeout in milliseconds.
        """
        if not _PLAYWRIGHT_AVAILABLE:
            raise ImportError(
                "Playwright is not installed.\n"
                "Run:  pip install playwright\n"
                "Then: python -m playwright install chromium"
            )

        self._headless     = headless
        self._slow_mo      = slow_mo
        self._timeout      = timeout

        self._pw:      Optional[Playwright]     = None
        self._browser: Optional[Browser]        = None
        self._context: Optional[BrowserContext] = None
        self._page:    Optional[Page]           = None  # active tab

        # Register cleanup so browser never stays open as zombie
        atexit.register(self._safe_close)
        print("[BROWSER] BrowserAutomation initialised. Browser launches on first action.")

    # ── Session management ────────────────────────────────────────────────────

    def _ensure_session(self) -> None:
        """Launch browser + context + initial tab if not already running."""
        if self._browser is not None and self._browser.is_connected():
            # Session already live — make sure we have a valid active page
            if self._page is None or self._page.is_closed():
                self._page = self._context.new_page()
                print("[BROWSER] Active tab was closed — opened a new one.")
            return

        print("[BROWSER] Launching Chromium…")
        self._pw      = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self._headless,
            slow_mo=self._slow_mo,
            args=["--start-maximized"],
        )
        self._context = self._browser.new_context(
            viewport=None,              # use OS window size
            no_viewport=True,
        )
        self._context.set_default_timeout(self._timeout)
        self._page = self._context.new_page()
        print("[BROWSER] Browser ready.")

    def _active_page(self) -> Page:
        """Return the active page, ensuring session is alive."""
        self._ensure_session()
        return self._page  # type: ignore[return-value]

    def _safe_close(self) -> None:
        """Silent cleanup — called by atexit or __del__."""
        try:
            if self._browser and self._browser.is_connected():
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        finally:
            self._browser = None
            self._context = None
            self._page    = None
            self._pw      = None

    def _go(self, url: str, label: str) -> Result:
        """
        Navigate the active tab to *url* and return a result dict.
        Central navigation primitive used by all public methods.
        """
        url = _ensure_scheme(url)
        try:
            page = self._active_page()
            print(f"[BROWSER] Navigating to: {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=self._timeout)
            print(f"[BROWSER] {label} — loaded OK")
            return _ok(label, url=url)
        except PWTimeoutError:
            msg = f"Page timed out after {self._timeout // 1000}s: {url}"
            print(f"[BROWSER][TIMEOUT] {msg}")
            return _err(msg, url=url)
        except Exception as exc:
            msg = f"Navigation failed: {exc}"
            print(f"[BROWSER][ERROR] {msg}")
            return _err(msg, url=url)

    # ── Public API ────────────────────────────────────────────────────────────

    def open_website(self, url: str) -> Result:
        """
        Navigate the active tab to *url*.

        Args:
            url: Full URL or bare domain (e.g. 'github.com').

        Returns:
            success / error result dict.
        """
        if not url or not url.strip():
            return _err("URL cannot be empty.")
        url = _ensure_scheme(url.strip())
        return self._go(url, f"Opened {url}")

    # Alias
    navigate = open_website

    def google_search(self, query: str) -> Result:
        """
        Open Google and search for *query*.

        Args:
            query: Search terms, e.g. 'python asyncio tutorial'.

        Returns:
            success / error result dict.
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

        Returns:
            success / error result dict.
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
            url: Optional URL to open in the new tab.

        Returns:
            success / error result dict.
        """
        try:
            self._ensure_session()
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
        If it was the last tab, the browser context remains open.
        """
        try:
            self._ensure_session()
            pages = self._context.pages

            if not pages:
                return _err("No open tabs to close.")

            closing = self._page
            remaining = [p for p in pages if p != closing]

            closing.close()
            print("[BROWSER] Closed active tab.")

            # Switch focus to previous tab if one exists
            if remaining:
                self._page = remaining[-1]
                print(f"[BROWSER] Switched to tab: {self._page.url}")
                return _ok(f"Tab closed. Active tab: {self._page.url}")
            else:
                # All tabs closed — open blank tab to keep session alive
                self._page = self._context.new_page()
                print("[BROWSER] All tabs closed — opened blank tab to keep session.")
                return _ok("Last tab closed. Browser session still active.")
        except Exception as exc:
            return _err(f"Failed to close tab: {exc}")

    def close_browser(self) -> Result:
        """
        Fully shut down the browser and Playwright session.
        After this call, the next action will re-launch the browser.
        """
        try:
            if self._browser is None or not self._browser.is_connected():
                return _ok("Browser was not running.")
            self._safe_close()
            print("[BROWSER] Browser closed.")
            return _ok("Browser closed successfully.")
        except Exception as exc:
            return _err(f"Error during browser shutdown: {exc}")

    def status(self) -> Result:
        """Return current session state."""
        if self._browser is None or not self._browser.is_connected():
            return _ok(
                "Browser is not running.",
                running=False,
                tabs=0,
                active_url=None,
            )

        pages    = self._context.pages if self._context else []
        tab_urls = [p.url for p in pages]
        active   = self._page.url if self._page and not self._page.is_closed() else None

        return _ok(
            f"Browser running. {len(pages)} tab(s) open.",
            running=True,
            tabs=len(pages),
            active_url=active,
            all_tabs=tab_urls,
        )

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __del__(self) -> None:
        self._safe_close()

    def __repr__(self) -> str:
        running = self._browser is not None and self._browser.is_connected()
        tabs    = len(self._context.pages) if running and self._context else 0
        return f"<BrowserAutomation running={running} tabs={tabs}>"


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
    """Interactive CLI for testing browser automation."""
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

        # ── Parse command ──────────────────────────────────────────────────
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

        elif cmd in ("close", "closebrowser"):
            result = bot.close_browser()

        else:
            print(f"  Unknown command: {cmd!r}. Type 'help' for usage.")
            continue

        # ── Print result ──────────────────────────────────────────────────
        status  = result.get("status", "error")
        message = result.get("message", "")
        icon    = "[+]" if status == "success" else "[x]"
        print(f"  {icon} {message}")

        # Extra info for status command
        if cmd == "status" and status == "success":
            print(f"      Running   : {result.get('running')}")
            print(f"      Open tabs : {result.get('tabs')}")
            print(f"      Active URL: {result.get('active_url')}")
        print()


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not _PLAYWRIGHT_AVAILABLE:
        print("[ERROR] Playwright is not installed.")
        print("  Run:  pip install playwright")
        print("  Then: python -m playwright install chromium")
        sys.exit(1)

    _run_cli()
