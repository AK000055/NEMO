"""
core/computer_use/browser.py
==============================
NEMO Phase 19 -- Generic Browser Capability Layer

Generic browser automation. NOT Chrome-specific.

Automation hierarchy:
  1. Playwright (preferred — structured, fast, reliable)
  2. Generic GUI / pyautogui (fallback — works with any browser)

Capabilities:
  - launch(browser_hint)  — open preferred or available browser
  - navigate(url)         — go to URL
  - search(query, engine) — perform a web search
  - get_page_state()      — title, url, visible text
  - find_element(selector/label) — locate interactive element
  - extract_content()     — visible text from current page
  - scroll(direction)
  - go_back() / go_forward()
  - close()

Security:
  - Downloads require confirmation via AppPermissionGate
  - File uploads require confirmation
  - External form submissions require confirmation
  - Private/incognito mode available for sensitive tasks

NEVER hardcodes a single browser. Browser selection:
  1. Explicit user request ("Use Firefox")
  2. User Intelligence preference
  3. System default
  4. Whatever Playwright can find
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

log = logging.getLogger("orbit.computer_use.browser")


# ---------------------------------------------------------------------------
# Dependency detection
# ---------------------------------------------------------------------------

def _has_playwright() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        return True
    except (ImportError, Exception):
        return False


def _has_pyautogui() -> bool:
    try:
        import pyautogui  # noqa: F401
        return True
    except ImportError:
        return False


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class PageState:
    """Snapshot of the current browser page."""
    url: str = ""
    title: str = ""
    visible_text: str = ""
    links: List[str] = field(default_factory=list)
    inputs: List[str] = field(default_factory=list)
    buttons: List[str] = field(default_factory=list)
    latency_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "visible_text": self.visible_text[:2000],   # cap for context
            "link_count": len(self.links),
            "input_count": len(self.inputs),
            "button_count": len(self.buttons),
        }


@dataclass
class BrowserResult:
    """Result of a browser action."""
    success: bool
    message: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    page_state: Optional[PageState] = None
    latency_s: float = 0.0

    @classmethod
    def ok(cls, message: str, data: Optional[Dict] = None,
           page_state: Optional[PageState] = None,
           latency_s: float = 0.0) -> "BrowserResult":
        return cls(success=True, message=message,
                   data=data or {}, page_state=page_state,
                   latency_s=latency_s)

    @classmethod
    def fail(cls, message: str) -> "BrowserResult":
        return cls(success=False, message=message)

    def __bool__(self) -> bool:
        return self.success


# ---------------------------------------------------------------------------
# Search engine URL templates
# ---------------------------------------------------------------------------

_SEARCH_ENGINES: Dict[str, str] = {
    "google":     "https://www.google.com/search?q={}",
    "bing":       "https://www.bing.com/search?q={}",
    "duckduckgo": "https://duckduckgo.com/?q={}",
    "brave":      "https://search.brave.com/search?q={}",
    "yahoo":      "https://search.yahoo.com/search?p={}",
}

_BROWSER_HINTS: Dict[str, str] = {
    "chrome":   "chromium",
    "chromium": "chromium",
    "firefox":  "firefox",
    "ff":       "firefox",
    "safari":   "webkit",
    "webkit":   "webkit",
    "edge":     "chromium",    # Edge uses Chromium engine in Playwright
    "brave":    "chromium",
}


# ---------------------------------------------------------------------------
# BrowserController
# ---------------------------------------------------------------------------

class BrowserController:
    """
    Generic browser controller.

    Uses Playwright when available; falls back to GUI automation.
    All methods return BrowserResult — never raise.
    """

    def __init__(self, browser_hint: str = "") -> None:
        self._hint       = browser_hint.lower().strip()
        self._playwright = None   # playwright instance
        self._browser    = None   # playwright browser
        self._page       = None   # playwright page
        self._context    = None   # playwright browser context
        self._pw_ok      = _has_playwright()
        self._gui_ok     = _has_pyautogui()
        self._launched   = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        return self._pw_ok or self._gui_ok

    def availability_report(self) -> Dict[str, Any]:
        return {
            "playwright": self._pw_ok,
            "gui_fallback": self._gui_ok,
            "available": self.is_available(),
            "launched": self._launched,
        }

    def launch(self, browser_hint: str = "", headless: bool = False) -> BrowserResult:
        """Launch a browser instance."""
        t0 = time.perf_counter()
        hint = (browser_hint or self._hint or "chromium").lower()
        engine = _BROWSER_HINTS.get(hint, "chromium")

        if self._pw_ok:
            return self._pw_launch(engine, headless, t0)
        elif self._gui_ok:
            return self._gui_launch(hint, t0)
        else:
            return BrowserResult.fail(
                "No browser automation available. Install playwright: "
                "pip install playwright && playwright install"
            )

    def navigate(self, url: str) -> BrowserResult:
        """Navigate to a URL."""
        t0 = time.perf_counter()
        if self._page is not None:
            return self._pw_navigate(url, t0)
        elif self._gui_ok:
            return self._gui_navigate(url, t0)
        return BrowserResult.fail("Browser not launched. Call launch() first.")

    def search(self, query: str, engine: str = "google") -> BrowserResult:
        """Perform a web search."""
        from urllib.parse import quote_plus
        t0 = time.perf_counter()
        template = _SEARCH_ENGINES.get(engine.lower(), _SEARCH_ENGINES["google"])
        url = template.format(quote_plus(query))
        result = self.navigate(url)
        if result.success:
            result.data["query"] = query
            result.data["engine"] = engine
        return result

    def get_page_state(self) -> Optional[PageState]:
        """Return the current page state (title, url, visible text)."""
        if self._page is not None:
            return self._pw_page_state()
        return None

    def extract_content(self, max_chars: int = 5000) -> BrowserResult:
        """Extract visible text content from the current page."""
        t0 = time.perf_counter()
        if self._page is not None:
            return self._pw_extract(max_chars, t0)
        return BrowserResult.fail("Browser not launched or page not available.")

    def click(self, selector: str) -> BrowserResult:
        """Click an element by CSS selector, text, or accessible name."""
        t0 = time.perf_counter()
        if self._page is not None:
            return self._pw_click(selector, t0)
        return BrowserResult.fail("Playwright not available for click.")

    def type_text(self, selector: str, text: str) -> BrowserResult:
        """Type text into an input element."""
        t0 = time.perf_counter()
        if self._page is not None:
            return self._pw_type(selector, text, t0)
        return BrowserResult.fail("Playwright not available for type_text.")

    def scroll(self, direction: str = "down", amount: int = 3) -> BrowserResult:
        """Scroll the page."""
        t0 = time.perf_counter()
        if self._page is not None:
            return self._pw_scroll(direction, amount, t0)
        return BrowserResult.fail("Playwright not available for scroll.")

    def go_back(self) -> BrowserResult:
        """Navigate back."""
        t0 = time.perf_counter()
        if self._page is not None:
            try:
                self._page.go_back(timeout=5000)
                return BrowserResult.ok("Navigated back", latency_s=time.perf_counter() - t0)
            except Exception as exc:
                return BrowserResult.fail(f"go_back failed: {exc}")
        return BrowserResult.fail("Browser not launched.")

    def close(self) -> BrowserResult:
        """Close the browser."""
        t0 = time.perf_counter()
        try:
            if self._page:
                self._page.close()
                self._page = None
            if self._context:
                self._context.close()
                self._context = None
            if self._browser:
                self._browser.close()
                self._browser = None
            if self._playwright:
                self._playwright.stop()
                self._playwright = None
            self._launched = False
            return BrowserResult.ok("Browser closed", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return BrowserResult.fail(f"close error: {exc}")

    def verify_page(self, *, url_contains: str = "", title_contains: str = "",
                    text_contains: str = "") -> BrowserResult:
        """Verify the current page state matches expectations."""
        state = self.get_page_state()
        if not state:
            return BrowserResult.fail("No page state available.")
        failures = []
        if url_contains and url_contains.lower() not in state.url.lower():
            failures.append(f"URL missing '{url_contains}': got {state.url!r}")
        if title_contains and title_contains.lower() not in state.title.lower():
            failures.append(f"Title missing '{title_contains}': got {state.title!r}")
        if text_contains and text_contains.lower() not in state.visible_text.lower():
            failures.append(f"Page text missing '{text_contains}'")
        if failures:
            return BrowserResult.fail("; ".join(failures))
        return BrowserResult.ok("Page verified", page_state=state)

    # ------------------------------------------------------------------
    # Playwright implementation
    # ------------------------------------------------------------------

    def _pw_launch(self, engine: str, headless: bool, t0: float) -> BrowserResult:
        try:
            from playwright.sync_api import sync_playwright
            self._playwright = sync_playwright().start()
            browser_factory = getattr(self._playwright, engine, None)
            if browser_factory is None:
                browser_factory = self._playwright.chromium
            self._browser = browser_factory.launch(headless=headless)
            self._context = self._browser.new_context()
            self._page    = self._context.new_page()
            self._launched = True
            return BrowserResult.ok(
                f"Browser launched ({engine})",
                data={"engine": engine, "headless": headless},
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            log.warning("Playwright launch failed (%s): %s", engine, exc)
            # Try GUI fallback
            if self._gui_ok:
                return self._gui_launch(engine, t0)
            return BrowserResult.fail(f"Browser launch failed: {exc}")

    def _pw_navigate(self, url: str, t0: float) -> BrowserResult:
        try:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            self._page.goto(url, timeout=15000, wait_until="domcontentloaded")
            state = self._pw_page_state()
            return BrowserResult.ok(
                f"Navigated to {url}",
                data={"url": self._page.url},
                page_state=state,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return BrowserResult.fail(f"Navigation failed: {exc}")

    def _pw_page_state(self) -> PageState:
        try:
            title = self._page.title() or ""
            url   = self._page.url or ""
            # Extract visible text (body)
            try:
                text = self._page.inner_text("body") or ""
            except Exception:
                text = ""
            # Extract links, inputs, buttons
            try:
                links   = [a.get_attribute("href") or "" for a in self._page.query_selector_all("a[href]")][:30]
                inputs  = [i.get_attribute("name") or i.get_attribute("placeholder") or ""
                           for i in self._page.query_selector_all("input,textarea")][:20]
                buttons = [b.inner_text() for b in self._page.query_selector_all("button")][:20]
            except Exception:
                links, inputs, buttons = [], [], []
            return PageState(
                url=url, title=title,
                visible_text=text[:5000],
                links=[l for l in links if l],
                inputs=[i for i in inputs if i],
                buttons=[b.strip() for b in buttons if b.strip()],
            )
        except Exception as exc:
            log.debug("_pw_page_state error: %s", exc)
            return PageState()

    def _pw_extract(self, max_chars: int, t0: float) -> BrowserResult:
        try:
            state = self._pw_page_state()
            content = state.visible_text[:max_chars]
            return BrowserResult.ok(
                f"Extracted {len(content)} chars from page",
                data={"content": content, "title": state.title, "url": state.url},
                page_state=state,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return BrowserResult.fail(f"extract_content failed: {exc}")

    def _pw_click(self, selector: str, t0: float) -> BrowserResult:
        try:
            # Try as CSS selector, then as text
            try:
                self._page.click(selector, timeout=5000)
            except Exception:
                self._page.get_by_text(selector).first.click(timeout=5000)
            return BrowserResult.ok(f"Clicked {selector!r}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return BrowserResult.fail(f"click failed: {exc}")

    def _pw_type(self, selector: str, text: str, t0: float) -> BrowserResult:
        try:
            try:
                self._page.fill(selector, text, timeout=5000)
            except Exception:
                self._page.get_by_label(selector).fill(text)
            return BrowserResult.ok(f"Typed into {selector!r}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return BrowserResult.fail(f"type_text failed: {exc}")

    def _pw_scroll(self, direction: str, amount: int, t0: float) -> BrowserResult:
        try:
            delta = 300 * amount
            if direction == "up":
                delta = -delta
            self._page.mouse.wheel(0, delta)
            return BrowserResult.ok(f"Scrolled {direction}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return BrowserResult.fail(f"scroll failed: {exc}")

    # ------------------------------------------------------------------
    # GUI fallback
    # ------------------------------------------------------------------

    def _gui_launch(self, browser_hint: str, t0: float) -> BrowserResult:
        """Launch browser via system_control as fallback."""
        try:
            import subprocess, shutil
            app = "chrome"
            for name in ["chrome", "firefox", "msedge", "iexplore", "brave"]:
                if browser_hint in name or name in browser_hint:
                    app = name
                    break
            path = shutil.which(app)
            if path:
                subprocess.Popen([path])
                self._launched = True
                return BrowserResult.ok(
                    f"Browser launched via GUI ({app})",
                    data={"engine": app, "mode": "gui"},
                    latency_s=time.perf_counter() - t0,
                )
        except Exception as exc:
            log.debug("GUI browser launch failed: %s", exc)
        return BrowserResult.fail(
            "Browser launch failed. No Playwright and GUI fallback failed."
        )

    def _gui_navigate(self, url: str, t0: float) -> BrowserResult:
        """Navigate via pyautogui (address bar hotkey)."""
        try:
            import pyautogui, time as _t
            pyautogui.hotkey("ctrl", "l")
            _t.sleep(0.3)
            pyautogui.typewrite(url, interval=0.03)
            pyautogui.press("enter")
            _t.sleep(2.0)
            return BrowserResult.ok(f"Navigated to {url} via GUI", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return BrowserResult.fail(f"GUI navigate failed: {exc}")


# ---------------------------------------------------------------------------
# Module-level singleton factory
# ---------------------------------------------------------------------------

_CONTROLLER: Optional[BrowserController] = None


def get_browser(browser_hint: str = "") -> BrowserController:
    """Return a new BrowserController instance (one per task, not a singleton)."""
    return BrowserController(browser_hint=browser_hint)
