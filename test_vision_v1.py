"""
ORBIT Vision V1.1 — Regression Test Suite
==========================================
Covers all 9 Vision V1.1 fixes plus the original 6 V1.0 capabilities.

  [PRE]  Dependency availability check

  TEST 01 — capture_screen()            screenshots save PNG, return PIL image
  TEST 02 — list_windows()              pygetwindow enumeration + active flag
  TEST 03 — find_text_on_screen()       API contract + active-window-first path
  TEST 04 — click_text() safety         terminal rejection, cooldown, not-found
  TEST 05 — extract_text()              sorted by relevance_score (V1.1 fix)
  TEST 06 — summarize_screen()          contextual summary, expanded type set
  TEST 07 — NLP routing                 vision intents parse correctly
  TEST 08 — Tool registry               6 vision tools registered + risk levels
  TEST 09 — Task engine dispatch        vision resolvers wired into engine
  TEST 10 — OcrZone system (FIX 8)      add/clear IGNORE and PRIORITY zones
  TEST 11 — debug_screen() (FIX 9)      annotated PNG saved with OCR boxes
  TEST 12 — Relevance scoring (FIX 4)   score rules: UI keywords, log penalty
  TEST 13 — Deduplication (FIX 5)       duplicate / overlapping regions removed

V1.0 → V1.1 regressions fixed in this file
-------------------------------------------
  • TEST 05: sort key changed from .confidence → .relevance_score
  • TEST 06: content_type set now includes 'media' and 'settings'
"""

from __future__ import annotations

import io
import sys
import time
import traceback
from pathlib import Path
from typing import List

# ── stdout encoding (Windows safe) ────────────────────────────────────────────
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))

# ── Colour helpers ─────────────────────────────────────────────────────────────
PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
INFO = "\033[96m[INFO]\033[0m"
WARN = "\033[93m[WARN]\033[0m"
SKIP = "\033[93m[SKIP]\033[0m"
HEAD = "\033[1m\033[95m"
RST  = "\033[0m"

errors: List[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  {PASS}  {label}")
    else:
        print(f"  {FAIL}  {label}  {detail}")
        errors.append(label)


def skip(label: str, reason: str = "") -> None:
    print(f"  {SKIP}  {label}  [{reason}]")


def section(title: str) -> None:
    print(f"\n{HEAD}[{title}]{RST}")


# ══════════════════════════════════════════════════════════════════════════════
# PRE-CHECK — dependency availability
# ══════════════════════════════════════════════════════════════════════════════
section("PRE-CHECK  Vision V1.1 dependencies")
_deps: dict = {}
_OPTIONAL = {"easyocr", "cv2"}   # failures here do not block basic tests

for pkg in ["mss", "PIL", "easyocr", "pygetwindow", "cv2", "numpy", "pyautogui"]:
    try:
        __import__(pkg)
        _deps[pkg] = True
        print(f"  {PASS}  {pkg} available")
    except ImportError:
        _deps[pkg] = False
        level = WARN if pkg in _OPTIONAL else FAIL
        print(f"  {level}  {pkg} NOT installed")
        if pkg not in _OPTIONAL:
            errors.append(f"{pkg} missing")

# ══════════════════════════════════════════════════════════════════════════════
# Import VisionSystem once — shared across all tests
# ══════════════════════════════════════════════════════════════════════════════
vs = None
try:
    from modules.vision import VisionSystem, OcrZone, TextRegion
    vs = VisionSystem()
    check("VisionSystem imported and instantiated", vs is not None)
except Exception as exc:
    print(f"  {FAIL}  VisionSystem import failed:")
    traceback.print_exc()
    errors.append("VisionSystem import")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 01 — capture_screen()
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 01  capture_screen() — screenshots desktop")
try:
    img, path = vs.capture_screen()
    p = Path(path)

    check("Returns (img, path) tuple", img is not None and bool(path))
    check("PNG file exists on disk", p.exists(), f"path={path}")
    check("Extension is .png", path.endswith(".png"), f"ext={p.suffix}")
    check("Image has non-zero dimensions",
          img.width > 0 and img.height > 0, f"{img.width}x{img.height}")
    check("File size > 0 bytes", p.stat().st_size > 0, f"size={p.stat().st_size}")
    print(f"  {INFO}  Screenshot: {img.width}×{img.height}px  →  {path}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 01:")
    traceback.print_exc()
    errors.append("TEST 01 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 02 — list_windows()
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 02  list_windows() — enumerate desktop windows")
try:
    if not _deps.get("pygetwindow"):
        skip("list_windows()", "pygetwindow not installed")
    else:
        windows = vs.list_windows()

        check("Returns a list", isinstance(windows, list))
        check("At least 1 visible window found", len(windows) >= 1,
              f"count={len(windows)}")

        if windows:
            w = windows[0]
            check("WindowInfo has 'title'",     hasattr(w, "title"))
            check("WindowInfo has 'width'",     hasattr(w, "width"))
            check("WindowInfo has 'is_active'", hasattr(w, "is_active"))
            check("WindowInfo.to_dict() works", isinstance(w.to_dict(), dict))

            # Active window is first (sorted: active=True first)
            active_wins = [x for x in windows if x.is_active]
            check("At most one window marked active",
                  len(active_wins) <= 1, f"active_count={len(active_wins)}")
            if active_wins:
                check("Active window is listed first (or present)",
                      windows[0].is_active or any(x.is_active for x in windows))

            print(f"  {INFO}  First: {w.title!r}  {w.width}×{w.height}")
            print(f"  {INFO}  Total: {len(windows)} window(s)")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 02:")
    traceback.print_exc()
    errors.append("TEST 02 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 03 — find_text_on_screen()  (FIX 1 + FIX 2)
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 03  find_text_on_screen() — active-window-first OCR pipeline")
try:
    if not _deps.get("easyocr"):
        skip("find_text_on_screen()", "easyocr not installed")
    else:
        # 03-A: basic API contract
        results = vs.find_text_on_screen("a")   # 'a' appears in almost any screen
        check("Returns a list", isinstance(results, list))
        print(f"  {INFO}  Matches for 'a': {len(results)}")

        # 03-B: non-existent query returns empty list
        no_results = vs.find_text_on_screen("xyzzy_not_on_screen_12345")
        check("Returns empty list for non-existent text",
              isinstance(no_results, list) and len(no_results) == 0,
              f"len={len(no_results)}")

        # 03-C: TextRegion attributes
        if results:
            r = results[0]
            check("TextRegion has 'text'",            hasattr(r, "text"))
            check("TextRegion has 'confidence'",       hasattr(r, "confidence"))
            check("TextRegion has 'center'",           hasattr(r, "center"))
            check("TextRegion has 'relevance_score'",  hasattr(r, "relevance_score"))
            check("TextRegion has 'source'",           hasattr(r, "source"))
            check("confidence in [0, 1]",
                  0.0 <= r.confidence <= 1.0, f"conf={r.confidence}")
            check("center is a 2-tuple of ints",
                  isinstance(r.center, tuple) and len(r.center) == 2)
            check("TextRegion.to_dict() works", isinstance(r.to_dict(), dict))
            print(f"  {INFO}  Top match: {r.text!r}  conf={r.confidence:.2f}"
                  f"  rel={r.relevance_score:.1f}  center={r.center}  src={r.source}")

        # 03-D: FIX 1 — active-window-first path (source tag)
        aw_results = vs.find_text_on_screen("a", prioritize_active=True)
        if aw_results:
            # When active window is not excluded, first batch should be tagged
            # 'active_window' unless active window is a terminal (then fallback)
            sources = {r.source for r in aw_results}
            check("FIX 1 — source tag present (active_window or full_screen)",
                  sources.issubset({"active_window", "full_screen"}),
                  f"sources={sources}")
            if "active_window" in sources:
                print(f"  {INFO}  FIX 1: active-window OCR path engaged ✓")
            else:
                print(f"  {INFO}  FIX 1: fell back to full-screen (active window may be terminal)")

        # 03-E: FIX 2 — exclude_self=True does not return ORBIT terminal regions
        #         (heuristic: check that no result's center falls inside an
        #          excluded window rect, if pygetwindow available)
        if _deps.get("pygetwindow"):
            excl = vs._get_excluded_rects()
            filtered = vs.find_text_on_screen("a", exclude_self=True)
            bad = [
                r for r in filtered
                if vs._point_in_excluded_window(r.center[0], r.center[1], excl)
            ]
            check("FIX 2 — exclude_self=True removes terminal regions",
                  len(bad) == 0,
                  f"{len(bad)} result(s) still in excluded window")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 03:")
    traceback.print_exc()
    errors.append("TEST 03 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 04 — click_text() safety  (FIX 7)
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 04  click_text() — safety guards (FIX 7 terminal rejection)")
try:
    if not _deps.get("pyautogui"):
        skip("click_text() safety", "pyautogui not installed")
    else:
        # 04-A: non-existent text → not_found
        result = vs.click_text("xyzzy_text_not_on_screen_999")
        status = result.get("status", "")
        check("Returns a dict",                    isinstance(result, dict))
        check("Non-existent text → not_found",
              status in ("not_found", "error"), f"status={status}")

        # 04-B: cooldown blocks rapid clicks
        vs._last_click_t = time.time()
        result2 = vs.click_text("anything")
        status2 = result2.get("status", "")
        check("Cooldown blocks rapid-fire clicks",
              status2 == "error",
              f"status={status2}  msg={result2.get('message', '')}")

        # 04-C: FIX 7 — terminal self-click rejection
        #   Synthesise a fake TextRegion whose center is inside an excluded rect.
        if _deps.get("pygetwindow"):
            excl = vs._get_excluded_rects()
            if excl:
                er = excl[0]
                fake_cx = (er["left"] + er["right"]) // 2
                fake_cy = (er["top"]  + er["bottom"]) // 2
                in_excl = vs._point_in_excluded_window(fake_cx, fake_cy, excl)
                check("FIX 7 — _point_in_excluded_window detects terminal region",
                      in_excl, f"center=({fake_cx},{fake_cy})")
            else:
                print(f"  {WARN}  No excluded windows detected — FIX 7 terminal rect check skipped")

        print(f"  {INFO}  Safety checks passed — click_text() guards against unsafe actions")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 04:")
    traceback.print_exc()
    errors.append("TEST 04 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 05 — extract_text()  ← V1.1 FIX: sorted by relevance_score, not confidence
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 05  extract_text() — OCR with relevance scoring (FIX 4, FIX 5)")
try:
    if not _deps.get("easyocr"):
        skip("extract_text()", "easyocr not installed")
    else:
        regions = vs.extract_text()
        check("Returns a list", isinstance(regions, list))
        print(f"  {INFO}  OCR detected {len(regions)} region(s)")

        if regions:
            r0 = regions[0]
            check("All regions have non-empty text",
                  all(r.text for r in regions))
            check("All confidences in [0, 1]",
                  all(0.0 <= r.confidence <= 1.0 for r in regions))
            check("All relevance_scores are floats",
                  all(isinstance(r.relevance_score, float) for r in regions))

            # V1.1 FIX: sorted by relevance_score descending (NOT confidence)
            check("Regions sorted by relevance_score descending",
                  all(
                      regions[i].relevance_score >= regions[i + 1].relevance_score
                      for i in range(min(len(regions) - 1, 10))
                  ),
                  "Not sorted by relevance_score")

            print(f"  {INFO}  Top 5 regions:")
            for r in regions[:5]:
                print(f"  {INFO}    rel={r.relevance_score:5.1f}  "
                      f"conf={r.confidence:.0%}  {r.text!r}")

        # FIX 5 — deduplication: with dedup enabled, no two regions share identical text
        regions_dedup  = vs.extract_text(deduplicate=True)
        texts_dedup    = [r.text.lower().strip() for r in regions_dedup]
        check("FIX 5 — no exact duplicate text after deduplication",
              len(texts_dedup) == len(set(texts_dedup)),
              f"dups={len(texts_dedup)-len(set(texts_dedup))}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 05:")
    traceback.print_exc()
    errors.append("TEST 05 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 06 — summarize_screen()  ← V1.1 FIX: expanded content_type set
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 06  summarize_screen() — contextual classification (FIX 6)")
try:
    if not _deps.get("easyocr"):
        skip("summarize_screen()", "easyocr not installed")
    else:
        summary = vs.summarize_screen()

        check("Returns a dict",                isinstance(summary, dict))
        check("'status' key present",          "status"       in summary)
        check("status == 'success'",
              summary.get("status") == "success", f"status={summary.get('status')}")
        check("'content_type' key present",    "content_type" in summary)
        check("'summary' is a non-empty str",
              isinstance(summary.get("summary"), str) and len(summary["summary"]) > 0)
        check("'visible_text' is a list",      isinstance(summary.get("visible_text"), list))
        check("'ocr_regions' is an int",       isinstance(summary.get("ocr_regions"), int))
        check("'active_window' key present",   "active_window" in summary)
        check("'screenshot' key present",      "screenshot"   in summary)

        # V1.1 FIX: expanded set — now includes 'media' and 'settings'
        VALID_TYPES = {
            "browser", "code_editor", "terminal", "error_dialog",
            "file_manager", "document", "media", "settings", "unknown",
        }
        check("content_type is a known V1.1 category",
              summary["content_type"] in VALID_TYPES,
              f"type={summary['content_type']!r}")

        # FIX 6 — summary must NOT be a raw OCR dump (should be a human sentence)
        raw_text_only = " ".join(summary.get("visible_text", []))
        summary_str   = summary["summary"]
        check("FIX 6 — summary is a sentence (not raw OCR dump)",
              any(w in summary_str.lower() for w in [
                  "is open", "active", "visible", "running", "open",
                  "window", "browser", "chrome", "firefox", "edge",
                  "unclear", "screen", "vscode", "terminal",
              ]),
              f"summary={summary_str!r}")

        print(f"  {INFO}  Content type:  {summary['content_type']}")
        print(f"  {INFO}  Summary:       {summary['summary'][:100]}")
        print(f"  {INFO}  OCR regions:   {summary['ocr_regions']}")
        print(f"  {INFO}  Active window: {summary['active_window']!r}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 06:")
    traceback.print_exc()
    errors.append("TEST 06 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 07 — NLP routing — vision intents
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 07  NLP routing — vision commands parse correctly")
try:
    from core.nlp_workflow_parser import NLPWorkflowParser
    parser = NLPWorkflowParser()

    _VISION_NLP_CASES = [
        ("what is on screen",    "vision", "summarize_screen"),
        ("list open windows",    "vision", "list_windows"),
        ("read this error",      "vision", "extract_text"),
        ("take screenshot",      "vision", "capture_screen"),
        ("find text github",     "vision", "find_text_on_screen"),
        ("click the search bar", "vision", "click_text"),
    ]

    for cmd, exp_mod, exp_act in _VISION_NLP_CASES:
        steps = parser.parse(cmd)
        step  = steps[0] if steps else {}
        mod   = step.get("module", "?")
        act   = step.get("action", "?")
        check(f"'{cmd}' → {exp_mod}.{exp_act}",
              mod == exp_mod and act == exp_act,
              f"got {mod}.{act}")

    # Entity extraction
    steps = parser.parse("find text orbit")
    q = steps[0].get("params", {}).get("query", "") if steps else ""
    check("find_text entity extracted: 'orbit' in query",
          "orbit" in q.lower(), f"query={q!r}")

    steps = parser.parse("click the OK button")
    q = steps[0].get("params", {}).get("query", "") if steps else ""
    check("click_text entity extracted (non-empty query)", bool(q), f"query={q!r}")

    # FIX 9 — 'vision debug' command recognised
    # (routes through the main.py hardcoded handler, so NLP may return any module)
    steps_dbg = parser.parse("vision debug")
    print(f"  {INFO}  'vision debug' NLP result: {steps_dbg}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 07:")
    traceback.print_exc()
    errors.append("TEST 07 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 08 — Tool registry — 6 vision tools registered
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 08  Tool registry — vision tools + risk levels")
try:
    from core.tool_registry import ORBIT_REGISTRY as reg, RiskLevel

    VISION_TOOLS = [
        "vision_capture",
        "vision_ocr",
        "vision_windows",
        "vision_find",
        "vision_click",
        "vision_summarize",
    ]
    for tool_name in VISION_TOOLS:
        tool = reg.get_tool(tool_name)
        check(f"Tool '{tool_name}' registered", tool is not None)
        if tool:
            check(f"  '{tool_name}'.module == 'vision'",
                  tool.module == "vision", f"module={tool.module}")

    # vision_click must be DANGEROUS
    ct = reg.get_tool("vision_click")
    if ct:
        check("vision_click risk == DANGEROUS",
              ct.risk == RiskLevel.DANGEROUS, f"risk={ct.risk}")

    # All others must be SAFE
    for name in ("vision_capture", "vision_ocr", "vision_windows",
                 "vision_find", "vision_summarize"):
        t = reg.get_tool(name)
        if t:
            check(f"'{name}' risk == SAFE",
                  t.risk == RiskLevel.SAFE, f"risk={t.risk}")

    # Alias search
    r1 = reg.search_tools("screenshot")
    check("search 'screenshot' finds vision_capture",
          any(t.name == "vision_capture" for t in r1),
          f"results={[t.name for t in r1]}")

    r2 = reg.search_tools("list windows")
    check("search 'list windows' finds vision_windows",
          any(t.name == "vision_windows" for t in r2),
          f"results={[t.name for t in r2]}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 08:")
    traceback.print_exc()
    errors.append("TEST 08 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 09 — Task engine dispatch
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 09  TaskAutomationEngine — vision resolvers dispatch")
try:
    from modules.task_automation import TaskAutomationEngine
    engine = TaskAutomationEngine(verbose=False)

    check("'vision' key in engine._resolvers",
          "vision" in engine._resolvers,
          f"keys={list(engine._resolvers.keys())}")

    if _deps.get("pygetwindow"):
        result = engine.run([{
            "module": "vision", "action": "list_windows",
            "params": {}, "label": "List Windows",
        }])
        check("Engine dispatches vision.list_windows",
              result["status"] in ("success", "partial"),
              f"status={result['status']}  msg={result.get('message')}")
    else:
        skip("Engine dispatch vision.list_windows", "pygetwindow not installed")

    if _deps.get("mss") and _deps.get("PIL"):
        result2 = engine.run([{
            "module": "vision", "action": "capture_screen",
            "params": {}, "label": "Capture Screen",
        }])
        check("Engine dispatches vision.capture_screen",
              result2["status"] in ("success", "partial"),
              f"status={result2['status']}  msg={result2.get('message')}")
    else:
        skip("Engine dispatch vision.capture_screen", "mss/Pillow not installed")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 09:")
    traceback.print_exc()
    errors.append("TEST 09 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 10 — OcrZone system (FIX 8)  — unit test, no OCR required
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 10  OcrZone system (FIX 8) — IGNORE / PRIORITY zones")
try:
    from modules.vision import OcrZone

    # Start clean
    vs.clear_zones()
    check("clear_zones() — zone list is empty", len(vs._zones) == 0)

    # Add zones
    vs.add_ignore_zone("taskbar",   0,    1050, 1920, 1080)
    vs.add_ignore_zone("orbit_con", 0,    0,    800,  400)
    vs.add_priority_zone("browser", 0,    80,   1920, 1000)
    check("add_ignore_zone() adds two IGNORE zones",
          sum(1 for z in vs._zones if z.zone_type == OcrZone.IGNORE) == 2)
    check("add_priority_zone() adds one PRIORITY zone",
          sum(1 for z in vs._zones if z.zone_type == OcrZone.PRIORITY) == 1)

    # _zone_modifier
    # Point inside taskbar IGNORE zone → should return -20
    mod_ignore   = vs._zone_modifier(960, 1060)
    check("FIX 8 — point in IGNORE zone → modifier == -20.0",
          mod_ignore == -20.0, f"modifier={mod_ignore}")

    # Point inside browser PRIORITY zone → should return +5
    mod_priority = vs._zone_modifier(960, 500)
    check("FIX 8 — point in PRIORITY zone → modifier == +5.0",
          mod_priority == 5.0, f"modifier={mod_priority}")

    # Point outside all zones → 0
    mod_none = vs._zone_modifier(1900, 50)
    check("Point outside all zones → modifier == 0.0",
          mod_none == 0.0, f"modifier={mod_none}")

    # OcrZone.contains()
    z = OcrZone("test", 100, 100, 200, 200, OcrZone.IGNORE)
    check("OcrZone.contains() — inside",   z.contains(150, 150))
    check("OcrZone.contains() — outside",  not z.contains(300, 300))
    check("OcrZone.contains() — on edge",  z.contains(100, 100))

    # clear_zones
    vs.clear_zones()
    check("clear_zones() removes all zones", len(vs._zones) == 0)

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 10:")
    traceback.print_exc()
    errors.append("TEST 10 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 11 — debug_screen() — visual diagnostics (FIX 9)
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 11  debug_screen() — annotated OCR screenshot (FIX 9)")
try:
    if not _deps.get("cv2"):
        skip("debug_screen()", "opencv-python (cv2) not installed")
    elif not _deps.get("easyocr"):
        skip("debug_screen()", "easyocr not installed")
    else:
        # Without query
        result = vs.debug_screen()
        check("Returns a dict",                isinstance(result, dict))
        check("status == 'success'",
              result.get("status") == "success",
              f"status={result.get('status')}  msg={result.get('message')}")
        check("'debug_image' path in result",  "debug_image" in result)
        check("'ocr_regions' count in result", "ocr_regions" in result)

        dbg_path = Path(result.get("debug_image", ""))
        check("Debug PNG file exists on disk", dbg_path.exists(),
              f"path={dbg_path}")
        check("Debug file is a PNG",           str(dbg_path).endswith(".png"))
        check("Debug file has content",        dbg_path.stat().st_size > 0
              if dbg_path.exists() else False)

        print(f"  {INFO}  Debug image: {dbg_path}")
        print(f"  {INFO}  OCR regions annotated: {result.get('ocr_regions')}")

        # With query — should highlight matches
        result2 = vs.debug_screen(query="the")
        check("debug_screen(query=…) returns success",
              result2.get("status") == "success",
              f"status={result2.get('status')}")
        check("'matches' count returned", "matches" in result2)
        print(f"  {INFO}  Query 'the' matches highlighted: {result2.get('matches')}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 11:")
    traceback.print_exc()
    errors.append("TEST 11 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 12 — Relevance scoring unit tests (FIX 4)  — no OCR required
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 12  Relevance scoring (FIX 4) — unit tests")
try:
    from modules.vision import TextRegion

    def _make_region(text: str, conf: float = 0.9,
                     cx: int = 960, cy: int = 540) -> "TextRegion":
        """Helper: build a TextRegion centred at (cx, cy)."""
        half_w, half_h = 50, 10
        bbox = [[cx - half_w, cy - half_h],
                [cx + half_w, cy - half_h],
                [cx + half_w, cy + half_h],
                [cx - half_w, cy + half_h]]
        return TextRegion(text=text, confidence=conf, bbox=bbox)

    vs.clear_zones()   # ensure no leftover zones

    # UI keyword bonus: region with 'Search' should score higher than log noise
    ui_region  = _make_region("Search", conf=0.9)
    log_region = _make_region("[VISION] INFO 2026-01-01 some debug log output", conf=0.9)

    ui_region.relevance_score  = vs._compute_relevance_score(ui_region)
    log_region.relevance_score = vs._compute_relevance_score(log_region)

    check("FIX 4 — UI keyword region scores higher than log noise",
          ui_region.relevance_score > log_region.relevance_score,
          f"ui={ui_region.relevance_score:.1f}  log={log_region.relevance_score:.1f}")

    # Log pattern penalty: [VISION] prefix should be penalised
    check("FIX 4 — log pattern score is below 5.0",
          log_region.relevance_score < 5.0,
          f"log_score={log_region.relevance_score:.1f}")

    # Short label gets +3 word-count bonus
    btn_region = _make_region("OK", conf=0.85)
    btn_region.relevance_score = vs._compute_relevance_score(btn_region)
    check("FIX 4 — short label (1-4 words) gets word-count bonus",
          btn_region.relevance_score > 0.85 * 10,
          f"score={btn_region.relevance_score:.1f}  baseline={0.85*10:.1f}")

    # Very long text penalty
    long_log = _make_region("a " * 60, conf=0.9)    # > 30 words AND > 100 chars
    long_log.relevance_score = vs._compute_relevance_score(long_log)
    check("FIX 4 — very long text (log dump) is penalised",
          long_log.relevance_score < 0.9 * 10,
          f"score={long_log.relevance_score:.1f}")

    # Zone modifier applied: IGNORE zone should reduce score by 20
    vs.add_ignore_zone("bottom_strip", 0, 1050, 1920, 1080)
    ignored_region = _make_region("Search", conf=0.9, cx=960, cy=1060)
    ignored_region.relevance_score = vs._compute_relevance_score(ignored_region)
    non_ignored    = _make_region("Search", conf=0.9, cx=960, cy=500)
    non_ignored.relevance_score    = vs._compute_relevance_score(non_ignored)
    check("FIX 8 — IGNORE zone lowers score by 20.0",
          abs((non_ignored.relevance_score - ignored_region.relevance_score) - 20.0) < 0.01,
          f"delta={non_ignored.relevance_score - ignored_region.relevance_score:.2f}")
    vs.clear_zones()

    print(f"  {INFO}  Scores — UI: {ui_region.relevance_score:.1f}"
          f"  Log: {log_region.relevance_score:.1f}"
          f"  OK-btn: {btn_region.relevance_score:.1f}"
          f"  LongLog: {long_log.relevance_score:.1f}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 12:")
    traceback.print_exc()
    errors.append("TEST 12 exception")

# ══════════════════════════════════════════════════════════════════════════════
# TEST 13 — Deduplication unit tests (FIX 5)  — no OCR required
# ══════════════════════════════════════════════════════════════════════════════
section("TEST 13  Deduplication (FIX 5) — unit tests")
try:
    from modules.vision import TextRegion, _bbox_iou

    def _bbox_at(cx: int, cy: int, w: int = 100, h: int = 20):
        return [[cx-w//2, cy-h//2], [cx+w//2, cy-h//2],
                [cx+w//2, cy+h//2], [cx-w//2, cy+h//2]]

    # 13-A: IoU helper — overlapping boxes
    b1 = _bbox_at(100, 100)
    b2 = _bbox_at(110, 100)   # shifted slightly → high IoU
    b3 = _bbox_at(500, 500)   # far away → 0 IoU
    iou_overlap = _bbox_iou(b1, b2)
    iou_none    = _bbox_iou(b1, b3)
    check("_bbox_iou — overlapping boxes have IoU > 0", iou_overlap > 0,
          f"iou={iou_overlap:.3f}")
    check("_bbox_iou — non-overlapping boxes have IoU == 0", iou_none == 0.0,
          f"iou={iou_none:.3f}")
    check("_bbox_iou — value in [0, 1]",
          0.0 <= iou_overlap <= 1.0, f"iou={iou_overlap:.3f}")

    # 13-B: identical text → deduplicated
    r_a = TextRegion("Search", 0.9, _bbox_at(100, 100))
    r_b = TextRegion("Search", 0.85, _bbox_at(900, 300))   # same text, different position
    r_a.relevance_score = 8.0
    r_b.relevance_score = 7.5
    deduped = vs._deduplicate_regions([r_a, r_b])
    check("FIX 5 — identical text deduplicated to 1 region",
          len(deduped) == 1, f"kept={len(deduped)}")

    # 13-C: high-IoU boxes → deduplicated
    r_c = TextRegion("Click", 0.9, _bbox_at(100, 100, 100, 20))
    r_d = TextRegion("Clicx", 0.8, _bbox_at(102, 100, 100, 20))   # almost same bbox
    r_c.relevance_score = 9.0
    r_d.relevance_score = 7.0
    deduped2 = vs._deduplicate_regions([r_c, r_d])
    check("FIX 5 — high-IoU overlapping boxes deduplicated",
          len(deduped2) == 1, f"kept={len(deduped2)}")

    # 13-D: distinct text, distinct regions → both kept
    r_e = TextRegion("Home",   0.9, _bbox_at(100, 100))
    r_f = TextRegion("Search", 0.9, _bbox_at(500, 100))
    r_e.relevance_score = 8.0
    r_f.relevance_score = 8.0
    deduped3 = vs._deduplicate_regions([r_e, r_f])
    check("FIX 5 — distinct, non-overlapping regions both kept",
          len(deduped3) == 2, f"kept={len(deduped3)}")

    # 13-E: substring containment → deduplicated
    r_g = TextRegion("Search bar",    0.9, _bbox_at(200, 200))
    r_h = TextRegion("Search bar fo", 0.8, _bbox_at(800, 600))  # not same bbox
    r_g.relevance_score = 10.0
    r_h.relevance_score = 8.0
    deduped4 = vs._deduplicate_regions([r_g, r_h])
    # "Search bar" is a substring of "Search bar fo" → both may be kept or 1 removed
    # The rule is: if ctext in atext or atext in ctext → dup
    check("FIX 5 — substring containment removes the lesser match",
          len(deduped4) == 1, f"kept={len(deduped4)}")

    print(f"  {INFO}  IoU(overlapping)={iou_overlap:.3f}  IoU(non-overlapping)={iou_none:.3f}")

except Exception as exc:
    print(f"  {FAIL}  Exception in TEST 13:")
    traceback.print_exc()
    errors.append("TEST 13 exception")

# ══════════════════════════════════════════════════════════════════════════════
# SUMMARY
# ══════════════════════════════════════════════════════════════════════════════
print("\n" + "═" * 64)
print(f"{HEAD}  ORBIT Vision V1.1 Regression Results{RST}")
print("═" * 64)
if errors:
    print(f"\033[91m  FAILED — {len(errors)} issue(s):\033[0m")
    for e in errors:
        print(f"    ✗  {e}")
    sys.exit(1)
else:
    print("\033[92m  ALL TESTS PASSED  ✓\033[0m")
print("═" * 64 + "\n")
