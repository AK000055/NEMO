"""
ORBIT — modules/vision.py
===========================
Vision V1.1 — Desktop screen awareness with visual context filtering.

Capabilities
------------
  capture_screen()           → PIL image + temp file path
  capture_region()           → PIL image cropped to rect + path
  extract_text()             → OCR text blocks (scored + deduplicated)
  list_windows()             → visible desktop windows
  find_text_on_screen()      → active-window-first text search
  click_text()               → mouse click with terminal rejection (DANGEROUS)
  summarize_screen()         → contextual classification summary
  debug_screen()             → annotated OCR screenshot for diagnostics

Vision V1.1 Improvements (9 Fixes)
------------------------------------
  FIX 1 — Active window OCR prioritization: region-aware capture, not full-screen first.
  FIX 2 — ORBIT terminal / console exclusion (configurable EXCLUDED_WINDOW_PATTERNS).
  FIX 3 — Region-aware OCR: crop active window, fall back to full screen only if needed.
  FIX 4 — UI relevance scoring: buttons/inputs/labels > logs/debug/repetitive noise.
  FIX 5 — OCR deduplication: overlapping regions and identical text removed.
  FIX 6 — Context-aware summaries: window title + heuristic, not raw OCR dump.
  FIX 7 — Click safety: reject terminal self-clicks, low-confidence, ambiguous matches.
  FIX 8 — IGNORE_ZONES / PRIORITY_ZONES: configurable screen exclusion/priority areas.
  FIX 9 — Visual diagnostics mode: annotated screenshot with OpenCV bounding boxes.

Dependencies
------------
  mss, Pillow, easyocr, pygetwindow, opencv-python, numpy, pyautogui

Architecture
------------
  VisionSystem is instantiated once by TaskAutomationEngine and reused.
  The easyocr Reader is loaded lazily on first OCR call (~3s first time).

Safety
------
  click_text() enforces:
    * Confidence >= 0.60 (reject low-confidence)
    * No ambiguous matches (multiple hits → error unless force=True)
    * Target must NOT be inside an excluded window (terminal rejection)
    * Coordinates must be within screen bounds
    * 1-second cooldown between programmatic clicks
    * All clicks logged with [VISION] prefix

Logging
-------
  All output through _vlog() → print() with [VISION] prefix.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.vision")


# ── Internal logging helper ───────────────────────────────────────────────────

def _vlog(msg: str) -> None:
    """Print a [VISION]-prefixed log line and also emit to the logger."""
    print(f"[VISION] {msg}", flush=True)
    log.info(msg)


# ── Module-level helpers ──────────────────────────────────────────────────────

def _bbox_iou(bbox1: List[List[int]], bbox2: List[List[int]]) -> float:
    """Compute IoU between two quad bounding boxes (treated as axis-aligned rects)."""
    xs1 = [p[0] for p in bbox1]; ys1 = [p[1] for p in bbox1]
    xs2 = [p[0] for p in bbox2]; ys2 = [p[1] for p in bbox2]
    ix1 = max(min(xs1), min(xs2))
    iy1 = max(min(ys1), min(ys2))
    ix2 = min(max(xs1), max(xs2))
    iy2 = min(max(ys1), max(ys2))
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    area1 = (max(xs1) - min(xs1)) * (max(ys1) - min(ys1))
    area2 = (max(xs2) - min(xs2)) * (max(ys2) - min(ys2))
    union = area1 + area2 - inter
    return inter / union if union > 0 else 0.0


# Compiled once at import time
_RE_LOG_LINE = re.compile(
    r"(\["
    r"(?:VISION|ORBIT|INFO|ERROR|WARN(?:ING)?|DEBUG|CRITICAL|FATAL)"
    r"\]"
    r"|\d{4}[-/]\d{2}[-/]\d{2}"       # ISO date
    r"|\d{2}:\d{2}:\d{2}[.,]\d+"      # timestamp with ms
    r"|Traceback \(most recent"
    r'|File ".*?", line \d+'
    r")",
    re.IGNORECASE,
)

_UI_KEYWORDS = frozenset({
    # Action buttons
    "ok", "cancel", "submit", "apply", "confirm", "close", "save", "open",
    "delete", "add", "new", "edit", "update", "search", "find", "back",
    "next", "prev", "previous", "home", "reload", "refresh", "login",
    "logout", "yes", "no", "done", "continue", "skip", "finish",
    # Navigation / menus
    "menu", "file", "view", "help", "settings", "preferences", "tools",
    "tab", "tabs", "bookmark", "history", "downloads", "profile",
    # Browser / web
    "sign in", "sign up", "register", "subscribe", "download", "upload",
    "share", "copy", "paste", "select", "browse", "go", "run", "stop",
    # UI element keywords
    "button", "input", "checkbox", "radio", "dropdown", "select all",
    "show more", "load more", "see all", "expand", "collapse",
})


# ══════════════════════════════════════════════════════════════════════════════
# OcrZone — named screen region
# ══════════════════════════════════════════════════════════════════════════════

class OcrZone:
    """
    Named rectangular screen zone for routing OCR priority.

    zone_type:
        OcrZone.IGNORE    — regions whose centre falls here are penalised heavily.
        OcrZone.PRIORITY  — regions whose centre falls here get a score boost.
    """

    IGNORE   = "ignore"
    PRIORITY = "priority"

    __slots__ = ("name", "left", "top", "right", "bottom", "zone_type")

    def __init__(
        self,
        name: str,
        left: int,
        top: int,
        right: int,
        bottom: int,
        zone_type: str = IGNORE,
    ) -> None:
        self.name      = name
        self.left      = left
        self.top       = top
        self.right     = right
        self.bottom    = bottom
        self.zone_type = zone_type

    def contains(self, x: int, y: int) -> bool:
        """Return True if point (x, y) falls inside this zone."""
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def __repr__(self) -> str:
        return (
            f"<OcrZone {self.name!r} type={self.zone_type} "
            f"({self.left},{self.top})→({self.right},{self.bottom})>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# TextRegion — one OCR-detected text block
# ══════════════════════════════════════════════════════════════════════════════

class TextRegion:
    """
    Represents one OCR-detected text block.

    Attributes
    ----------
    text            : detected string
    confidence      : 0.0–1.0 float from easyocr
    bbox            : [[x1,y1],[x2,y1],[x2,y2],[x1,y2]]  (quad corners, screen coords)
    center          : (cx, cy)  integer pixel coordinates of the bounding box centre
    relevance_score : float — computed by VisionSystem._compute_relevance_score()
    source          : "active_window" | "full_screen" — where OCR was performed
    """

    __slots__ = ("text", "confidence", "bbox", "center", "relevance_score", "source")

    def __init__(
        self,
        text: str,
        confidence: float,
        bbox: List[List[int]],
        relevance_score: float = 0.0,
        source: str = "full_screen",
    ) -> None:
        self.text            = text
        self.confidence      = confidence
        self.bbox            = bbox
        self.relevance_score = relevance_score
        self.source          = source
        xs = [p[0] for p in bbox]
        ys = [p[1] for p in bbox]
        self.center: Tuple[int, int] = (
            int((min(xs) + max(xs)) / 2),
            int((min(ys) + max(ys)) / 2),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text":            self.text,
            "confidence":      round(self.confidence, 3),
            "bbox":            self.bbox,
            "center":          list(self.center),
            "relevance_score": round(self.relevance_score, 3),
            "source":          self.source,
        }

    def __repr__(self) -> str:
        return (
            f"<TextRegion text={self.text!r} "
            f"conf={self.confidence:.2f} rel={self.relevance_score:.1f} "
            f"center={self.center}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# WindowInfo — one visible desktop window
# ══════════════════════════════════════════════════════════════════════════════

class WindowInfo:
    """Lightweight descriptor for one visible desktop window."""

    __slots__ = ("title", "width", "height", "left", "top", "is_active")

    def __init__(
        self,
        title: str,
        width: int,
        height: int,
        left: int,
        top: int,
        is_active: bool,
    ) -> None:
        self.title     = title
        self.width     = width
        self.height    = height
        self.left      = left
        self.top       = top
        self.is_active = is_active

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title":     self.title,
            "width":     self.width,
            "height":    self.height,
            "left":      self.left,
            "top":       self.top,
            "is_active": self.is_active,
        }

    def __repr__(self) -> str:
        active = " [ACTIVE]" if self.is_active else ""
        return f"<WindowInfo title={self.title!r} {self.width}x{self.height}{active}>"


# ══════════════════════════════════════════════════════════════════════════════
# VisionSystem
# ══════════════════════════════════════════════════════════════════════════════

class VisionSystem:
    """
    ORBIT Vision V1.1 — desktop screen awareness with visual context filtering.

    Direct usage
    ------------
        vs = VisionSystem()
        img, path  = vs.capture_screen()
        img, path  = vs.capture_region(left, top, right, bottom)
        regions    = vs.extract_text()
        windows    = vs.list_windows()
        hits       = vs.find_text_on_screen("Search")
        result     = vs.click_text("Search")
        summary    = vs.summarize_screen()
        debug_info = vs.debug_screen(query="Search")

    Zone management
    ---------------
        vs.add_ignore_zone("taskbar", 0, 1160, 1920, 1200)
        vs.add_priority_zone("browser_viewport", 0, 80, 1920, 1080)
        vs.clear_zones()
    """

    # ── Safety constants ──────────────────────────────────────────────────────
    CONFIDENCE_THRESHOLD_OCR   = 0.30   # minimum easyocr confidence to keep
    CONFIDENCE_THRESHOLD_CLICK = 0.60   # minimum confidence to allow a click
    CLICK_COOLDOWN_SECONDS     = 1.0    # minimum gap between programmatic clicks
    MAX_CLICK_MATCHES          = 1      # refuse to click if >1 matches (ambiguous)
    IOU_DEDUP_THRESHOLD        = 0.40   # IoU above this → duplicate region

    # FIX 2 — ORBIT terminal / console exclusion patterns (case-insensitive)
    EXCLUDED_WINDOW_PATTERNS: List[str] = [
        "orbit",
        "powershell",
        "cmd.exe",
        "command prompt",
        "windows terminal",
        "python",
        "py.exe",
        "bash",
        "mintty",
        "conhost",
        "windows powershell",
    ]

    # Heuristic content classifiers: (label, keyword_set)
    _CLASSIFIERS = [
        ("browser",      {"http", "https", "www", ".com", ".org", ".net",
                          "search", "google", "chrome", "firefox", "edge",
                          "browser", "url", "tab", "reload", "bookmark", "opera"}),
        ("code_editor",  {"def ", "import ", "class ", "function", "return",
                          "const ", "let ", "var ", "from ", "module",
                          "vscode", "pycharm", "sublime", "atom", "editor"}),
        ("terminal",     {"c:\\", "c:/", "/home/", "/usr/", "$ ", "> ",
                          "cmd", "powershell", "bash", "zsh", "sh", "git ",
                          "pip ", "python ", "node ", "npm "}),
        ("error_dialog", {"error", "exception", "traceback", "failed",
                          "critical", "fatal", "denied", "invalid",
                          "warning", "unhandled", "crash"}),
        ("file_manager", {".txt", ".pdf", ".png", ".jpg", ".docx", ".xlsx",
                          ".py", ".js", ".mp4", ".zip", "folder", "directory",
                          "explorer", "documents", "downloads", "desktop"}),
        ("document",     {"the", "is", "are", "was", "were", "have",
                          "paragraph", "page", "word", "excel", "pdf",
                          "report", "summary", "note"}),
        ("media",        {"play", "pause", "stop", "resume", "volume",
                          "episode", "season", "watch", "stream", "video",
                          "music", "artist", "album", "playlist", "queue"}),
        ("settings",     {"settings", "preferences", "configuration", "options",
                          "general", "advanced", "privacy", "security",
                          "appearance", "display", "account", "profile"}),
    ]

    def __init__(self) -> None:
        self._ocr_reader    = None          # easyocr.Reader (lazy)
        self._last_click_t  = 0.0           # timestamp of last click (safety)
        self._temp_dir      = Path(tempfile.gettempdir()) / "orbit_vision"
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._zones: List[OcrZone] = []     # FIX 8 — user-defined zones
        _vlog("VisionSystem initialised (Vision V1.1)")

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 8 — Zone management
    # ══════════════════════════════════════════════════════════════════════════

    def add_ignore_zone(self, name: str, left: int, top: int,
                        right: int, bottom: int) -> None:
        """Add a named IGNORE zone. OCR text centred here will be penalised."""
        zone = OcrZone(name, left, top, right, bottom, OcrZone.IGNORE)
        self._zones.append(zone)
        _vlog(f"IGNORE zone added: {zone}")

    def add_priority_zone(self, name: str, left: int, top: int,
                          right: int, bottom: int) -> None:
        """Add a named PRIORITY zone. OCR text centred here gets a score boost."""
        zone = OcrZone(name, left, top, right, bottom, OcrZone.PRIORITY)
        self._zones.append(zone)
        _vlog(f"PRIORITY zone added: {zone}")

    def clear_zones(self) -> None:
        """Remove all configured IGNORE and PRIORITY zones."""
        self._zones.clear()
        _vlog("All OCR zones cleared")

    def _zone_modifier(self, cx: int, cy: int) -> float:
        """Return score delta based on which zone the point (cx, cy) falls in."""
        for zone in self._zones:
            if zone.contains(cx, cy):
                if zone.zone_type == OcrZone.IGNORE:
                    return -20.0   # effectively filters out
                elif zone.zone_type == OcrZone.PRIORITY:
                    return +5.0
        return 0.0

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 1 — Screenshot capture
    # ══════════════════════════════════════════════════════════════════════════

    def capture_screen(self, monitor: int = 1) -> Tuple[Any, str]:
        """
        Capture the entire desktop and return (PIL.Image, file_path).

        Args:
            monitor: Monitor index (1 = primary, 0 = all monitors combined).

        Returns:
            (PIL.Image object, absolute path to saved PNG)
        """
        _vlog("Capturing screen…")
        try:
            import mss
            from PIL import Image
        except ImportError as exc:
            raise RuntimeError(
                f"[VISION] Cannot capture screen — missing dependency: {exc}\n"
                "  Install with: pip install mss Pillow"
            ) from exc

        with mss.mss() as sct:
            monitors = sct.monitors
            if monitor >= len(monitors):
                monitor = 1
            mon = monitors[monitor]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        ts   = int(time.time())
        path = str(self._temp_dir / f"screenshot_{ts}.png")
        img.save(path)
        _vlog(f"Screenshot saved → {path}  ({img.width}×{img.height}px)")
        return img, path

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 3 — Region-aware capture
    # ══════════════════════════════════════════════════════════════════════════

    def capture_region(
        self, left: int, top: int, right: int, bottom: int
    ) -> Tuple[Any, str]:
        """
        Capture a specific screen region and return (PIL.Image, file_path).

        The returned image's pixel (px, py) maps to screen coordinate
        (left + px, top + py). extract_text_in_region() handles the offset
        automatically so all returned TextRegion coordinates are in screen space.

        Args:
            left, top, right, bottom: Screen pixel coordinates.
        """
        try:
            import mss
            from PIL import Image
        except ImportError as exc:
            raise RuntimeError(f"[VISION] Missing dependency: {exc}") from exc

        w = max(1, right - left)
        h = max(1, bottom - top)
        mon = {"left": left, "top": top, "width": w, "height": h}
        with mss.mss() as sct:
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        ts   = int(time.time())
        path = str(self._temp_dir / f"region_{ts}.png")
        img.save(path)
        return img, path

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 1 — Active window rect
    # ══════════════════════════════════════════════════════════════════════════

    def _get_active_window_rect(self) -> Optional[Dict[str, Any]]:
        """
        Return the screen rect of the current foreground window, or None.

        Returns:
            dict with keys: title, left, top, right, bottom
            or None if unavailable / excluded.
        """
        try:
            import pygetwindow as gw
            w = gw.getActiveWindow()
            if w is None:
                return None
            title = (w.title or "").strip()
            if w.width <= 0 or w.height <= 0:
                return None
            return {
                "title":  title,
                "left":   max(0, w.left),
                "top":    max(0, w.top),
                "right":  w.left + w.width,
                "bottom": w.top + w.height,
            }
        except Exception:
            return None

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 2 — Excluded window helpers
    # ══════════════════════════════════════════════════════════════════════════

    def _is_excluded_title(self, title: str) -> bool:
        """Return True if the window title matches any EXCLUDED_WINDOW_PATTERNS."""
        t_lower = title.lower()
        return any(pat in t_lower for pat in self.EXCLUDED_WINDOW_PATTERNS)

    def _get_excluded_rects(self) -> List[Dict[str, int]]:
        """Return bounding rects of all currently open excluded windows."""
        rects: List[Dict[str, int]] = []
        try:
            import pygetwindow as gw
            for w in gw.getAllWindows():
                try:
                    title = (w.title or "").strip()
                    if self._is_excluded_title(title) and w.width > 0:
                        rects.append({
                            "left":   w.left,
                            "top":    w.top,
                            "right":  w.left + w.width,
                            "bottom": w.top + w.height,
                        })
                except Exception:
                    continue
        except Exception:
            pass
        return rects

    def _point_in_excluded_window(
        self, cx: int, cy: int,
        excluded_rects: Optional[List[Dict[str, int]]] = None
    ) -> bool:
        """Return True if screen point (cx, cy) falls inside any excluded window."""
        if excluded_rects is None:
            excluded_rects = self._get_excluded_rects()
        for r in excluded_rects:
            if r["left"] <= cx <= r["right"] and r["top"] <= cy <= r["bottom"]:
                return True
        return False

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 2 — OCR engine (lazy)
    # ══════════════════════════════════════════════════════════════════════════

    def _get_ocr_reader(self):
        """Lazy-load the easyocr Reader (first call ~3 seconds)."""
        if self._ocr_reader is None:
            _vlog("Loading OCR engine (easyocr — first time may take a few seconds)…")
            try:
                import easyocr
            except ImportError:
                raise RuntimeError(
                    "[VISION] easyocr not installed. Run: pip install easyocr"
                )
            self._ocr_reader = easyocr.Reader(["en"], gpu=False, verbose=False)
            _vlog("OCR engine ready")
        return self._ocr_reader

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 4 — UI relevance scoring
    # ══════════════════════════════════════════════════════════════════════════

    def _compute_relevance_score(self, region: TextRegion) -> float:
        """
        Compute a relevance score for a TextRegion.

        Scoring rules:
          Base:          confidence * 10.0             (0–10)
          Word count:
            1–4 words:   +3.0   (likely a label or button)
            5–15 words:  +1.0   (reasonable content)
            >30 words:   -4.0   (log dump)
          Log pattern:   -8.0   ([VISION], [INFO], timestamps, tracebacks)
          UI keyword:    +4.0   (per keyword, capped at +6.0)
          Long text:     -5.0   (> 100 chars — likely a log line)
          All-uppercase: +1.0   (often a label or heading)
          Zone delta:    per OcrZone config
        """
        text   = region.text
        conf   = region.confidence
        cx, cy = region.center

        score  = conf * 10.0

        # Word count
        words = text.split()
        wc = len(words)
        if 1 <= wc <= 4:
            score += 3.0
        elif 5 <= wc <= 15:
            score += 1.0
        elif wc > 30:
            score -= 4.0

        # Log / noise pattern
        if _RE_LOG_LINE.search(text):
            score -= 8.0

        # Very long text (likely a paragraph or log line)
        if len(text) > 100:
            score -= 5.0

        # UI keywords
        t_lower = text.lower()
        kw_bonus = min(6.0, sum(4.0 for kw in _UI_KEYWORDS if kw in t_lower))
        score += kw_bonus

        # All-uppercase (likely a heading/label)
        if text.isupper() and len(text) > 1:
            score += 1.0

        # Zone modifier (FIX 8)
        score += self._zone_modifier(cx, cy)

        return score

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 5 — OCR deduplication
    # ══════════════════════════════════════════════════════════════════════════

    def _deduplicate_regions(self, regions: List[TextRegion]) -> List[TextRegion]:
        """
        Remove overlapping or duplicate OCR regions.

        Strategy:
          1. Sort by relevance_score descending (best first).
          2. For each candidate, skip if:
             a) Its text is an exact substring of an already-kept region, or
             b) Its bbox IoU with any kept region > IOU_DEDUP_THRESHOLD.
        """
        sorted_r = sorted(
            regions,
            key=lambda r: r.relevance_score,
            reverse=True,
        )
        kept: List[TextRegion] = []
        for candidate in sorted_r:
            ctext = candidate.text.lower().strip()
            is_dup = False
            for accepted in kept:
                atext = accepted.text.lower().strip()
                # Text containment check
                if ctext == atext or ctext in atext or atext in ctext:
                    is_dup = True
                    break
                # Spatial overlap check
                if _bbox_iou(candidate.bbox, accepted.bbox) > self.IOU_DEDUP_THRESHOLD:
                    is_dup = True
                    break
            if not is_dup:
                kept.append(candidate)
        return kept

    # ══════════════════════════════════════════════════════════════════════════
    # Internal: raw OCR on a numpy/PIL image, returning scored TextRegions
    # ══════════════════════════════════════════════════════════════════════════

    def _ocr_image(
        self,
        img,
        min_confidence: float,
        offset_x: int = 0,
        offset_y: int = 0,
        source: str = "full_screen",
    ) -> List[TextRegion]:
        """
        Run easyocr on a PIL image and return TextRegion list.

        Args:
            img:            PIL.Image to OCR.
            min_confidence: Minimum confidence to keep.
            offset_x:       Add to all x coordinates (for region crops).
            offset_y:       Add to all y coordinates (for region crops).
            source:         Tag attached to TextRegion.source.
        """
        try:
            import numpy as np
        except ImportError:
            raise RuntimeError("[VISION] numpy not installed. Run: pip install numpy")

        reader = self._get_ocr_reader()
        np_img = np.array(img)
        raw    = reader.readtext(np_img)

        regions: List[TextRegion] = []
        for (bbox, text, conf) in raw:
            if conf >= min_confidence and text.strip():
                bbox_screen = [
                    [int(p[0]) + offset_x, int(p[1]) + offset_y]
                    for p in bbox
                ]
                r = TextRegion(
                    text=text.strip(),
                    confidence=conf,
                    bbox=bbox_screen,
                    source=source,
                )
                r.relevance_score = self._compute_relevance_score(r)
                regions.append(r)
        return regions

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 2 — OCR (public, enhanced)
    # ══════════════════════════════════════════════════════════════════════════

    def extract_text(
        self,
        img=None,
        min_confidence: float = CONFIDENCE_THRESHOLD_OCR,
        deduplicate: bool = True,
        exclude_self: bool = True,
    ) -> List[TextRegion]:
        """
        Run OCR on a screenshot and return detected text regions.

        FIX 4: Each region gets a relevance_score.
        FIX 5: Duplicate / overlapping regions removed when deduplicate=True.
        FIX 2: Regions centred inside excluded (ORBIT/terminal) windows
               are removed when exclude_self=True.

        Args:
            img:            PIL.Image to OCR. If None, a fresh screenshot is taken.
            min_confidence: Minimum easyocr confidence score (default 0.30).
            deduplicate:    Remove overlapping / duplicate regions (default True).
            exclude_self:   Filter out regions in ORBIT terminal windows (default True).

        Returns:
            List of TextRegion objects sorted by relevance_score descending.
        """
        if img is None:
            img, _ = self.capture_screen()

        _vlog("Running OCR on captured image…")
        regions = self._ocr_image(img, min_confidence, source="full_screen")

        # FIX 2 — exclude terminal / ORBIT windows
        if exclude_self:
            excl_rects = self._get_excluded_rects()
            before = len(regions)
            regions = [
                r for r in regions
                if not self._point_in_excluded_window(r.center[0], r.center[1], excl_rects)
            ]
            removed = before - len(regions)
            if removed:
                _vlog(f"  Excluded {removed} region(s) inside terminal/ORBIT windows")

        # FIX 5 — deduplicate
        if deduplicate:
            before = len(regions)
            regions = self._deduplicate_regions(regions)
            removed = before - len(regions)
            if removed:
                _vlog(f"  Deduplicated {removed} overlapping/duplicate region(s)")

        # Sort by relevance_score descending
        regions.sort(key=lambda r: r.relevance_score, reverse=True)
        _vlog(f"OCR detected {len(regions)} text regions")
        return regions

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 3 — Region-aware OCR (active window crop)
    # ══════════════════════════════════════════════════════════════════════════

    def extract_text_in_region(
        self,
        left: int,
        top: int,
        right: int,
        bottom: int,
        min_confidence: float = CONFIDENCE_THRESHOLD_OCR,
    ) -> List[TextRegion]:
        """
        OCR a specific screen region. All returned coordinates are in screen space.

        Args:
            left, top, right, bottom: Screen pixel coordinates of the region.
            min_confidence:            Minimum OCR confidence.

        Returns:
            List of TextRegion objects with screen-space coordinates.
        """
        img, _ = self.capture_region(left, top, right, bottom)
        regions = self._ocr_image(
            img,
            min_confidence,
            offset_x=left,
            offset_y=top,
            source="active_window",
        )
        regions.sort(key=lambda r: r.relevance_score, reverse=True)
        return regions

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 3 — Window detection
    # ══════════════════════════════════════════════════════════════════════════

    def list_windows(self, include_empty_titles: bool = False) -> List[WindowInfo]:
        """
        Enumerate visible desktop windows.

        Args:
            include_empty_titles: Include windows with blank titles (default False).

        Returns:
            List of WindowInfo objects. Active window appears first.
        """
        _vlog("Enumerating visible windows…")
        try:
            import pygetwindow as gw
        except ImportError:
            raise RuntimeError(
                "[VISION] pygetwindow not installed. Run: pip install pygetwindow"
            )

        windows: List[WindowInfo] = []
        try:
            active_win  = gw.getActiveWindow()
            active_title = active_win.title if active_win else ""
        except Exception:
            active_title = ""

        try:
            all_wins = gw.getAllWindows()
        except Exception as exc:
            _vlog(f"Window enumeration error: {exc}")
            return []

        for w in all_wins:
            try:
                title = (w.title or "").strip()
                if not title and not include_empty_titles:
                    continue
                is_active = (title == active_title)
                info = WindowInfo(
                    title=title,
                    width=w.width,
                    height=w.height,
                    left=w.left,
                    top=w.top,
                    is_active=is_active,
                )
                windows.append(info)
            except Exception:
                continue

        windows.sort(key=lambda w: (not w.is_active, w.title.lower()))
        _vlog(f"Found {len(windows)} visible windows")
        for w in windows[:5]:
            flag = " [ACTIVE]" if w.is_active else ""
            _vlog(f"  Window: {w.title!r}  {w.width}x{w.height}{flag}")
        return windows

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 4 — Text search (FIX 1: active-window-first pipeline)
    # ══════════════════════════════════════════════════════════════════════════

    def find_text_on_screen(
        self,
        query: str,
        case_sensitive: bool = False,
        min_confidence: float = CONFIDENCE_THRESHOLD_OCR,
        prioritize_active: bool = True,
        exclude_self: bool = True,
    ) -> List[TextRegion]:
        """
        Locate text on screen using active-window-first OCR pipeline.

        FIX 1: OCRs the active foreground window region first.
               If matches are found there, returns them (faster + more relevant).
               Falls back to full-screen OCR if the active window is excluded or
               no match is found in the active window.

        FIX 2: Regions in ORBIT/terminal windows are excluded from results
               when exclude_self=True.

        Args:
            query:             Substring to search for in OCR'd text.
            case_sensitive:    If False (default), matching is case-insensitive.
            min_confidence:    Minimum OCR confidence.
            prioritize_active: Try active window region first (default True).
            exclude_self:      Filter out ORBIT/terminal regions (default True).

        Returns:
            List of matching TextRegion objects sorted by relevance_score.
        """
        if not query or not query.strip():
            return []

        _vlog(f"Searching screen for text: {query!r}")
        cmp_q = query if case_sensitive else query.lower()

        def _matches(r: TextRegion) -> bool:
            t = r.text if case_sensitive else r.text.lower()
            return cmp_q in t

        # ── Step 1: try active window first (FIX 1 + FIX 3) ─────────────────
        if prioritize_active:
            active_rect = self._get_active_window_rect()
            if active_rect and not self._is_excluded_title(active_rect["title"]):
                _vlog(
                    f"  Trying active window first: {active_rect['title']!r}  "
                    f"({active_rect['left']},{active_rect['top']}) → "
                    f"({active_rect['right']},{active_rect['bottom']})"
                )
                aw_regions = self.extract_text_in_region(
                    active_rect["left"], active_rect["top"],
                    active_rect["right"], active_rect["bottom"],
                    min_confidence=min_confidence,
                )
                aw_regions = self._deduplicate_regions(aw_regions)
                matches = [r for r in aw_regions if _matches(r)]
                if matches:
                    for r in matches:
                        _vlog(
                            f"  Found {r.text!r}  confidence={r.confidence:.2f}"
                            f"  relevance={r.relevance_score:.1f}  center={r.center}"
                            f"  [active window]"
                        )
                    _vlog(f"Found {len(matches)} match(es) for {query!r} [active window]")
                    return sorted(matches, key=lambda r: r.relevance_score, reverse=True)

        # ── Step 2: fall back to full-screen OCR ──────────────────────────────
        _vlog("  Falling back to full-screen OCR…")
        all_regions = self.extract_text(
            min_confidence=min_confidence,
            deduplicate=True,
            exclude_self=exclude_self,
        )
        matches = [r for r in all_regions if _matches(r)]

        if not matches:
            _vlog(f"Text not found on screen: {query!r}")
        else:
            for r in matches:
                _vlog(
                    f"  Found {r.text!r}  confidence={r.confidence:.2f}"
                    f"  relevance={r.relevance_score:.1f}  center={r.center}"
                )
            _vlog(f"Found {len(matches)} match(es) for {query!r}")

        return sorted(matches, key=lambda r: r.relevance_score, reverse=True)

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 5 — UI clicking (DANGEROUS) — FIX 7: terminal rejection
    # ══════════════════════════════════════════════════════════════════════════

    def click_text(
        self,
        query: str,
        force: bool = False,
        confirm: bool = True,
        exclude_self: bool = True,
    ) -> Dict[str, Any]:
        """
        Locate *query* text on screen and click its centre.

        Safety checks (all enforced by default):
          * Confidence >= CONFIDENCE_THRESHOLD_CLICK (0.60)
          * Only one match allowed unless force=True
          * FIX 7: Target must NOT be inside an ORBIT/terminal window
          * Coordinates must be within screen bounds
          * 1-second cooldown between clicks

        Args:
            query:       Text to locate and click.
            force:       Click first match even if multiple exist.
            confirm:     Formal param (reserved for future confirmation prompt).
            exclude_self: Reject clicks inside ORBIT/terminal windows (default True).

        Returns:
            dict with: status, message, coordinates, confidence
        """
        _vlog(f"click_text requested: {query!r}  force={force}")

        try:
            import pyautogui
        except ImportError:
            return {"status": "error", "message": "pyautogui not installed"}

        # ── Cooldown check ────────────────────────────────────────────────────
        now = time.time()
        if now - self._last_click_t < self.CLICK_COOLDOWN_SECONDS:
            wait = round(self.CLICK_COOLDOWN_SECONDS - (now - self._last_click_t), 2)
            return {
                "status":  "error",
                "message": f"Click cooldown active — wait {wait}s before next click",
            }

        # ── Find matches (active-window-first, high confidence) ───────────────
        matches = self.find_text_on_screen(
            query,
            min_confidence=self.CONFIDENCE_THRESHOLD_CLICK,
            prioritize_active=True,
            exclude_self=exclude_self,
        )

        if not matches:
            return {
                "status":  "not_found",
                "message": f"Text {query!r} not found on screen with confidence >= "
                           f"{self.CONFIDENCE_THRESHOLD_CLICK}",
            }

        if len(matches) > self.MAX_CLICK_MATCHES and not force:
            titles = [r.text for r in matches[:5]]
            return {
                "status":  "ambiguous",
                "message": f"Multiple matches for {query!r}: {titles}. "
                           "Use force=True to click the first match.",
            }

        target = matches[0]
        cx, cy = target.center

        # ── FIX 7: Terminal / ORBIT self-click rejection ───────────────────────
        if exclude_self:
            excl_rects = self._get_excluded_rects()
            if self._point_in_excluded_window(cx, cy, excl_rects):
                return {
                    "status":  "rejected",
                    "message": f"Click rejected — target ({cx},{cy}) is inside "
                               "an ORBIT/terminal window. Use exclude_self=False to override.",
                }

        # ── Screen bounds check ───────────────────────────────────────────────
        screen_w, screen_h = pyautogui.size()
        if not (0 <= cx < screen_w and 0 <= cy < screen_h):
            return {
                "status":  "out_of_bounds",
                "message": f"Target coordinates ({cx},{cy}) outside screen "
                           f"({screen_w}×{screen_h})",
            }

        _vlog(
            f"Click target confirmed: {target.text!r}  "
            f"confidence={target.confidence:.2f}  "
            f"relevance={target.relevance_score:.1f}  "
            f"source={target.source}"
        )
        _vlog(f"Clicking coordinates ({cx}, {cy})")

        pyautogui.moveTo(cx, cy, duration=0.3)
        pyautogui.click()
        self._last_click_t = time.time()

        _vlog(f"Click complete  target={target.text!r}  ({cx},{cy})")
        return {
            "status":      "success",
            "message":     f"Clicked {target.text!r} at ({cx},{cy})",
            "coordinates": [cx, cy],
            "confidence":  round(target.confidence, 3),
            "text":        target.text,
        }

    # ══════════════════════════════════════════════════════════════════════════
    # FEATURE 6 — Screen summarization (FIX 6: contextual, not OCR dump)
    # ══════════════════════════════════════════════════════════════════════════

    _BROWSER_NAMES = {
        "chrome": "Google Chrome",
        "firefox": "Firefox",
        "edge": "Microsoft Edge",
        "opera": "Opera",
        "safari": "Safari",
        "brave": "Brave",
    }

    def _build_contextual_summary(
        self,
        active_title: str,
        content_type: str,
        regions: List[TextRegion],
        window_count: int,
    ) -> str:
        """
        FIX 6 — Build a human-readable, context-aware summary.

        Uses the active window title as the primary signal rather than
        producing a raw OCR text dump.
        """
        parts: List[str] = []
        t_lower = active_title.lower()

        if active_title:
            # Browser: "Chrome is open on: GitHub"
            for key, name in self._BROWSER_NAMES.items():
                if key in t_lower:
                    page = active_title.split(" - ")[0].strip()
                    parts.append(f"{name} is open on: {page[:70]}")
                    break
            else:
                # Editor
                if "code" in t_lower or "vscode" in t_lower:
                    parts.append(f"VS Code is active — {active_title[:70]}")
                elif "pycharm" in t_lower:
                    parts.append(f"PyCharm is active — {active_title[:70]}")
                elif "notepad" in t_lower or "wordpad" in t_lower:
                    parts.append(f"Text editor open — {active_title[:70]}")
                # Terminal
                elif any(t in t_lower for t in ("powershell", "cmd", "terminal", "bash")):
                    parts.append(f"Terminal active — {active_title[:70]}")
                # Media
                elif any(t in t_lower for t in ("vlc", "spotify", "video", "music")):
                    parts.append(f"Media player open — {active_title[:70]}")
                else:
                    parts.append(f"Active window: {active_title[:70]}")
        else:
            _type_desc = {
                "browser":      "A web browser is open",
                "code_editor":  "A code editor or IDE is open",
                "terminal":     "A terminal or command-line interface is open",
                "error_dialog": "An error dialog or exception is visible",
                "file_manager": "A file manager or document viewer is open",
                "document":     "A document or text file is open",
                "media":        "A media application is open",
                "settings":     "A settings or preferences page is open",
                "unknown":      "Screen content is unclear",
            }
            parts.append(_type_desc.get(content_type, "Screen content unclear"))

        if window_count > 1:
            parts.append(f"{window_count} windows open")

        # Contextual text excerpt — only high-relevance, non-log text
        clean = [
            r.text for r in regions
            if r.relevance_score > 2.0 and len(r.text) < 60
        ][:6]
        if clean:
            excerpt = "  ·  ".join(clean)
            if len(excerpt) > 90:
                excerpt = excerpt[:87] + "…"
            parts.append(f'Visible: "{excerpt}"')

        return ". ".join(parts) + "."

    def summarize_screen(self) -> Dict[str, Any]:
        """
        Capture the screen, OCR it, and produce a contextual summary.

        FIX 6: Summary uses active window title as primary context signal,
               not a raw OCR text dump.

        Returns:
            {
                "status":        "success",
                "content_type":  str,
                "visible_text":  [str, …],
                "summary":       str,
                "window_count":  int,
                "ocr_regions":   int,
                "active_window": str,
                "screenshot":    str,
            }
        """
        _vlog("Summarizing screen…")

        img, path  = self.capture_screen()
        regions    = self.extract_text(img=img, deduplicate=True, exclude_self=True)
        all_text   = " ".join(r.text for r in regions).lower()

        window_count = 0
        active_title = ""
        try:
            windows      = self.list_windows()
            window_count = len(windows)
            active_wins  = [w for w in windows if w.is_active]
            if active_wins:
                active_title = active_wins[0].title
        except Exception:
            pass

        # Heuristic classification
        scores: Dict[str, int] = {}
        for label, keywords in self._CLASSIFIERS:
            score = sum(1 for kw in keywords if kw in all_text)
            if score > 0:
                scores[label] = score

        content_type = max(scores, key=lambda k: scores[k]) if scores else "unknown"

        # Top visible text (high-relevance only)
        top_texts = [r.text for r in regions if r.relevance_score > 1.0][:15]

        summary = self._build_contextual_summary(
            active_title, content_type, regions, window_count
        )

        _vlog(f"Screen classified as: {content_type!r}  ({len(regions)} OCR regions)")
        _vlog(f"Summary: {summary}")

        return {
            "status":        "success",
            "content_type":  content_type,
            "visible_text":  top_texts,
            "summary":       summary,
            "window_count":  window_count,
            "ocr_regions":   len(regions),
            "active_window": active_title,
            "screenshot":    path,
        }

    # ══════════════════════════════════════════════════════════════════════════
    # FIX 9 — Visual diagnostics mode
    # ══════════════════════════════════════════════════════════════════════════

    def debug_screen(self, query: Optional[str] = None) -> Dict[str, Any]:
        """
        Capture the screen, run OCR, and save an annotated PNG for diagnostics.

        Annotations:
          * All OCR regions drawn as coloured quads:
              green   → high relevance  (score > 6)
              yellow  → medium          (score 2–6)
              red     → low / noise     (score < 2)
          * Each region labelled with text (truncated) + confidence %
          * Query matches highlighted in blue with a filled dot at centre
          * Excluded window bounds drawn in magenta

        Args:
            query: Optional text to highlight matches for.

        Returns:
            {
                "status":       "success" | "error",
                "debug_image":  str (absolute path to annotated PNG),
                "ocr_regions":  int,
                "matches":      int,
                "message":      str,
            }
        """
        _vlog(f"Running vision debug mode{(' query=' + repr(query)) if query else ''}…")

        try:
            import cv2
            import numpy as np
        except ImportError:
            return {
                "status":  "error",
                "message": "opencv-python not installed. Run: pip install opencv-python",
            }

        img, screenshot_path = self.capture_screen()
        regions = self.extract_text(img=img, deduplicate=True, exclude_self=False)

        # Convert PIL → OpenCV BGR
        cv_img = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

        # ── Draw OCR regions ──────────────────────────────────────────────────
        for r in regions:
            score = r.relevance_score
            if score > 6.0:
                color = (0, 220, 50)      # green
            elif score > 2.0:
                color = (0, 200, 220)     # yellow (BGR)
            else:
                color = (0, 60, 200)      # red

            pts = np.array(r.bbox, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(cv_img, [pts], isClosed=True, color=color, thickness=2)

            # Label: truncated text + confidence
            label = f"{r.text[:22]} ({r.confidence:.0%})"
            cx, cy = r.center
            # Background rectangle for readability
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.38, 1)
            cv2.rectangle(
                cv_img,
                (cx - 2, cy - th - 4),
                (cx + tw + 2, cy),
                (20, 20, 20),
                -1,
            )
            cv2.putText(
                cv_img, label,
                (cx, cy - 3),
                cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1,
                cv2.LINE_AA,
            )

        # ── Highlight query matches ───────────────────────────────────────────
        match_count = 0
        if query:
            cmp_q = query.lower()
            for r in regions:
                if cmp_q in r.text.lower():
                    match_count += 1
                    pts = np.array(r.bbox, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(
                        cv_img, [pts], isClosed=True,
                        color=(255, 50, 0), thickness=3,
                    )
                    cx, cy = r.center
                    cv2.circle(cv_img, (cx, cy), 9, (255, 50, 0), -1)
                    _vlog(f"  Debug: match {r.text!r}  center=({cx},{cy})  "
                          f"conf={r.confidence:.2f}  rel={r.relevance_score:.1f}")

        # ── Draw excluded window bounds ───────────────────────────────────────
        excl_rects = self._get_excluded_rects()
        for er in excl_rects:
            cv2.rectangle(
                cv_img,
                (er["left"], er["top"]),
                (er["right"], er["bottom"]),
                (220, 0, 220),   # magenta
                2,
            )
            cv2.putText(
                cv_img, "EXCLUDED",
                (er["left"] + 4, er["top"] + 18),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 0, 220), 1,
                cv2.LINE_AA,
            )

        # ── Draw PRIORITY / IGNORE zones ─────────────────────────────────────
        for zone in self._zones:
            zc = (0, 180, 255) if zone.zone_type == OcrZone.PRIORITY else (0, 80, 180)
            cv2.rectangle(
                cv_img,
                (zone.left, zone.top),
                (zone.right, zone.bottom),
                zc, 2,
            )
            cv2.putText(
                cv_img, zone.name.upper(),
                (zone.left + 4, zone.top + 18),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, zc, 1,
                cv2.LINE_AA,
            )

        # ── Legend ────────────────────────────────────────────────────────────
        legend = [
            ("HIGH relevance",    (0, 220, 50)),
            ("MEDIUM relevance",  (0, 200, 220)),
            ("LOW / noise",       (0, 60, 200)),
            ("Query match",       (255, 50, 0)),
            ("Excluded window",   (220, 0, 220)),
        ]
        ly = 20
        for text_l, col in legend:
            cv2.rectangle(cv_img, (8, ly - 12), (22, ly + 2), col, -1)
            cv2.putText(
                cv_img, text_l,
                (28, ly),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, col, 1,
                cv2.LINE_AA,
            )
            ly += 20

        # ── Save annotated image ──────────────────────────────────────────────
        ts         = int(time.time())
        debug_path = str(self._temp_dir / f"debug_{ts}.png")
        cv2.imwrite(debug_path, cv_img)

        _vlog(f"Debug screenshot saved → {debug_path}")
        _vlog(
            f"  {len(regions)} OCR regions drawn  "
            f"{match_count} query match(es) highlighted"
        )

        return {
            "status":      "success",
            "debug_image": debug_path,
            "ocr_regions": len(regions),
            "matches":     match_count,
            "message":     (
                f"{len(regions)} regions annotated"
                + (f", {match_count} match(es) for {query!r}" if query else "")
                + f" → {debug_path}"
            ),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # Utility
    # ══════════════════════════════════════════════════════════════════════════

    def __repr__(self) -> str:
        ocr_ready = self._ocr_reader is not None
        return f"<VisionSystem ocr_ready={ocr_ready} zones={len(self._zones)}>"
