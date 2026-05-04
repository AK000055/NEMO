"""
ORBIT — test_nlp_parser.py
===========================
Unit-test suite for core/nlp_workflow_parser.py.

Run:
    python test_nlp_parser.py      # from orbit/ project root

Coverage
--------
  * Existing intents: google_search, youtube_search, open_website,
    open_chatgpt, open_gmail, open_application, system actions, file ops.
  * NEW — browser tab management:
      - new tab / open new tab / open another tab / create tab / another tab
      - close tab / close current tab / remove tab
  * Fallback for unrecognised input.
  * Multi-step (chained) commands.
"""
import sys
from pathlib import Path

# Force UTF-8 on Windows consoles
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.nlp_workflow_parser import NLPWorkflowParser

# ── Helpers ───────────────────────────────────────────────────────────────────
PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []

parser = NLPWorkflowParser(verbose=False)


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  <- {detail}" if detail else "")
        print(msg)
        _failures.append(label)


def _first_step(command: str) -> dict:
    """Parse *command* and return the first workflow step."""
    return parser.parse(command)[0]


def _step_is(step: dict, module: str, action: str) -> bool:
    return step.get("module") == module and step.get("action") == action


# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("  ORBIT NLP Workflow Parser — Test Suite")
print("=" * 68)
print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP A: Tab management (NEW)
# ─────────────────────────────────────────────────────────────────────────────
print("  [A] Browser tab management")
print("  " + "-" * 64)

# A01 — "new tab"
s = _first_step("new tab")
_check(
    "A01: 'new tab' → browser.new_tab",
    _step_is(s, "browser", "new_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A02 — "open new tab"
s = _first_step("open new tab")
_check(
    "A02: 'open new tab' → browser.new_tab",
    _step_is(s, "browser", "new_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A03 — "open another tab"
s = _first_step("open another tab")
_check(
    "A03: 'open another tab' → browser.new_tab",
    _step_is(s, "browser", "new_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A04 — "create tab"
s = _first_step("create tab")
_check(
    "A04: 'create tab' → browser.new_tab",
    _step_is(s, "browser", "new_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A05 — "another tab"
s = _first_step("another tab")
_check(
    "A05: 'another tab' → browser.new_tab",
    _step_is(s, "browser", "new_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A06 — new_tab params should be empty dict (no URL given)
s = _first_step("new tab")
_check(
    "A06: 'new tab' params == {}",
    s.get("params") == {},
    f"got params={s.get('params')}",
)

# A07 — "new tab github.com" should extract url
s = _first_step("new tab github.com")
_check(
    "A07: 'new tab github.com' → params has 'url'",
    "url" in s.get("params", {}),
    f"got params={s.get('params')}",
)
_check(
    "A07b: url contains 'github.com'",
    "github.com" in s.get("params", {}).get("url", ""),
    f"got url={s.get('params', {}).get('url')}",
)

# A08 — "close tab"
s = _first_step("close tab")
_check(
    "A08: 'close tab' → browser.close_tab",
    _step_is(s, "browser", "close_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A09 — "close current tab"
s = _first_step("close current tab")
_check(
    "A09: 'close current tab' → browser.close_tab",
    _step_is(s, "browser", "close_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A10 — "remove tab"
s = _first_step("remove tab")
_check(
    "A10: 'remove tab' → browser.close_tab",
    _step_is(s, "browser", "close_tab"),
    f"got module={s.get('module')} action={s.get('action')}",
)

# A11 — close_tab params should be empty
s = _first_step("close tab")
_check(
    "A11: 'close tab' params == {}",
    s.get("params") == {},
    f"got params={s.get('params')}",
)

# A12 — intent meta check
s = _first_step("new tab")
_check(
    "A12: 'new tab' meta.intent == 'new_tab'",
    s.get("meta", {}).get("intent") == "new_tab",
    f"got intent={s.get('meta', {}).get('intent')}",
)

# A13 — confidence > 0
s = _first_step("close tab")
_check(
    "A13: 'close tab' confidence > 0",
    s.get("meta", {}).get("confidence", 0) > 0,
    f"got confidence={s.get('meta', {}).get('confidence')}",
)

# A14 — module must NOT be 'unknown'
for cmd in ("new tab", "open new tab", "close tab", "close current tab", "another tab"):
    s = _first_step(cmd)
    _check(
        f"A14: '{cmd}' does not fall back to unknown",
        s.get("module") != "unknown",
        f"got module={s.get('module')}, action={s.get('action')}",
    )

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP B: Existing browser intents (regression)
# ─────────────────────────────────────────────────────────────────────────────
print("  [B] Existing browser intents (regression)")
print("  " + "-" * 64)

s = _first_step("search python asyncio on google")
_check("B01: google_search recognised",
       _step_is(s, "browser", "google_search"),
       str(s.get("action")))
_check("B01b: query extracted",
       "python asyncio" in s.get("params", {}).get("query", ""),
       str(s.get("params")))

s = _first_step("youtube DBMS tutorial")
_check("B02: youtube_search recognised",
       _step_is(s, "browser", "youtube_search"),
       str(s.get("action")))

s = _first_step("open chatgpt")
_check("B03: open_chatgpt recognised",
       _step_is(s, "browser", "open_chatgpt"))

s = _first_step("open gmail")
_check("B04: open_gmail recognised",
       _step_is(s, "browser", "open_gmail"))

s = _first_step("open github.com")
_check("B05: open_website recognised",
       _step_is(s, "browser", "open_website"),
       str(s.get("action")))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP C: System & file intents (regression)
# ─────────────────────────────────────────────────────────────────────────────
print("  [C] System & file intents (regression)")
print("  " + "-" * 64)

s = _first_step("open notepad")
_check("C01: open_application recognised",
       _step_is(s, "system", "open_application"),
       str(s.get("action")))

s = _first_step("shutdown")
_check("C02: shutdown recognised",
       _step_is(s, "system", "shutdown"))

s = _first_step("create folder projects")
_check("C03: create_folder recognised",
       _step_is(s, "file", "create_folder"))

s = _first_step("delete file report.pdf")
_check("C04: delete_file recognised",
       _step_is(s, "file", "delete_file"))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP D: Multi-step / chained commands
# ─────────────────────────────────────────────────────────────────────────────
print("  [D] Multi-step commands")
print("  " + "-" * 64)

wf = parser.parse("search AI news, then new tab")
_check("D01: 2 steps produced",
       len(wf) == 2, f"got {len(wf)} steps: {[(s.get('module'),s.get('action')) for s in wf]}")
_check("D01b: step 1 is google_search",
       _step_is(wf[0], "browser", "google_search"),
       str(wf[0].get("action")))
_check("D01c: step 2 is new_tab",
       _step_is(wf[1], "browser", "new_tab"),
       str(wf[1].get("action")))

wf = parser.parse("open youtube then close tab")
_check("D02: 'open youtube then close tab' produces 2 steps",
       len(wf) == 2, f"got {len(wf)}")
_check("D02b: step 2 is close_tab",
       _step_is(wf[1], "browser", "close_tab"),
       str(wf[1].get("action")))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP E: Fallback / unknown
# ─────────────────────────────────────────────────────────────────────────────
print("  [E] Fallback behaviour")
print("  " + "-" * 64)

s = _first_step("what is the weather today")
_check("E01: unrecognised input → module='unknown'",
       s.get("module") == "unknown",
       str(s.get("module")))

s = _first_step("")
_check("E02: empty input → fallback step",
       s.get("module") == "unknown" or s.get("action") == "unrecognised",
       str(s))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP F: Workflow step schema
# ─────────────────────────────────────────────────────────────────────────────
print("  [F] Step schema conformance")
print("  " + "-" * 64)

REQUIRED_KEYS = {"module", "action", "params", "label", "meta"}

for cmd in ("new tab", "close tab", "search AI news", "open notepad"):
    s = _first_step(cmd)
    missing = REQUIRED_KEYS - set(s.keys())
    _check(
        f"F01: '{cmd}' step has all required keys",
        len(missing) == 0,
        f"missing: {missing}",
    )
    _check(
        f"F01b: '{cmd}' params is a dict",
        isinstance(s.get("params"), dict),
        str(type(s.get("params"))),
    )

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 68)
if _failures:
    print(f"\033[91m  {len(_failures)} TEST(S) FAILED:\033[0m")
    for f in _failures:
        print(f"    * {f}")
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("=" * 68)
print()

if _failures:
    sys.exit(1)
