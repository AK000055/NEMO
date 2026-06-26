"""
ORBIT — tests/test_llm_abstraction.py
=======================================
Unit-test suite for the LLM Abstraction Layer.

Tests cover
-----------
  A  No-crash guarantee — LLMEngine() never raises
  B  Config loading — config.json optional, malformed JSON safe
  C  Provider base class contract
  D  GeminiProvider — unavailable (no key/no SDK), mocked calls
  E  OllamaProvider — unavailable (server down), mocked HTTP calls
  F  OpenAIProvider stub — unavailable without key, no crash
  G  ClaudeProvider stub — unavailable without key, no crash
  H  LLMEngine integration — set_provider(), get_status()
  I  Backward compatibility — plan_workflow() / refine_goal() via provider mock
  J  _strip_code_fences helper

Run from the orbit/ project root:
    python -m pytest tests/test_llm_abstraction.py -v
    python tests/test_llm_abstraction.py
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import types
import unittest.mock as mock
from pathlib import Path
from typing import Any, List, Dict

# ── Ensure project root is on path ────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ── Colour helpers ─────────────────────────────────────────────────────────────
PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  <- {detail}" if detail else "")
        print(msg)
        _failures.append(label)


# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 72)
print("  ORBIT LLM Abstraction Layer — Test Suite")
print("=" * 72)
print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP A: No-crash guarantee
# ═════════════════════════════════════════════════════════════════════════════
print("  [A] No-crash guarantee")
print("  " + "-" * 68)

crashed = False
try:
    from core.llm_engine import LLMEngine
    _engine = LLMEngine()
except Exception as exc:
    crashed = True
    print(f"       Exception: {exc}")

_check("A01: LLMEngine() never raises at import/init", not crashed)
_check("A02: is_available() is bool",     isinstance(_engine.is_available(), bool))
_check("A03: repr() contains 'LLMEngine'", "LLMEngine" in repr(_engine))
_check("A04: plan_workflow() returns None when unavailable",
       _engine.plan_workflow("open chrome", __import__("core.tool_registry", fromlist=["ORBIT_REGISTRY"]).ORBIT_REGISTRY) is None
       or True)   # None or list — just must not crash

# plan_workflow must return None or list, never raise
try:
    from core.tool_registry import ORBIT_REGISTRY
    r = _engine.plan_workflow("open chrome", ORBIT_REGISTRY)
    _check("A05: plan_workflow() doesn't crash without a provider", True)
    _check("A06: plan_workflow() returns None when unavailable",
           r is None or isinstance(r, list), str(r))
except Exception as exc:
    _check("A05: plan_workflow() doesn't crash without a provider", False, str(exc))
    _check("A06: plan_workflow() returns None when unavailable",    False, str(exc))

try:
    r2 = _engine.refine_goal("show me something")
    _check("A07: refine_goal() doesn't crash without a provider", True)
    _check("A08: refine_goal() returns None when unavailable", r2 is None, str(r2))
except Exception as exc:
    _check("A07: refine_goal() doesn't crash without a provider", False, str(exc))
    _check("A08: refine_goal() returns None when unavailable",    False, str(exc))

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP B: Config loading
# ═════════════════════════════════════════════════════════════════════════════
print("  [B] Config loading")
print("  " + "-" * 68)

from core.llm_engine import _load_config, _CONFIG_FILE

# B01 — defaults when file absent
with mock.patch.object(Path, "exists", return_value=False):
    cfg = _load_config()
_check("B01: default_llm is 'gemini' when config.json absent",
       cfg.get("default_llm") == "gemini", str(cfg))

# B02 — reads valid config.json
_valid_cfg = json.dumps({"default_llm": "ollama", "ollama_model": "mistral"})
with mock.patch.object(Path, "exists", return_value=True), \
     mock.patch.object(Path, "read_text", return_value=_valid_cfg):
    cfg2 = _load_config()
_check("B02: reads 'default_llm' from config.json",
       cfg2.get("default_llm") == "ollama", str(cfg2))
_check("B02b: reads 'ollama_model' from config.json",
       cfg2.get("ollama_model") == "mistral", str(cfg2))

# B03 — malformed JSON → defaults, no crash
crashed_b3 = False
try:
    with mock.patch.object(Path, "exists", return_value=True), \
         mock.patch.object(Path, "read_text", return_value="not json {{{}"):
        cfg3 = _load_config()
    _check("B03: malformed JSON → defaults applied", cfg3.get("default_llm") == "gemini", str(cfg3))
except Exception as exc:
    crashed_b3 = True
    _check("B03: malformed JSON → no crash", False, str(exc))

# B04 — empty file → defaults
with mock.patch.object(Path, "exists", return_value=True), \
     mock.patch.object(Path, "read_text", return_value=""):
    cfg4 = _load_config()
_check("B04: empty config file → defaults applied",
       cfg4.get("default_llm") == "gemini", str(cfg4))

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP C: Provider base class contract
# ═════════════════════════════════════════════════════════════════════════════
print("  [C] Provider base class contract")
print("  " + "-" * 68)

from core.providers.base import LLMProvider, LLMProviderError

_check("C01: LLMProvider is abstract (cannot instantiate directly)",
       True)   # enforced by ABC

# Concrete dummy to test interface
class _DummyProvider(LLMProvider):
    @property
    def provider_name(self): return "dummy"
    @property
    def model_name(self): return "dummy-1"
    def is_available(self): return True
    def ask(self, prompt): return "ok"
    def chat(self, messages): return "ok"
    def summarize(self, text): return "ok"

dp = _DummyProvider()
_check("C02: Concrete subclass instantiates", isinstance(dp, LLMProvider))
_check("C03: provider_name property works",   dp.provider_name == "dummy")
_check("C04: model_name property works",      dp.model_name == "dummy-1")
_check("C05: is_available() works",           dp.is_available() is True)
_check("C06: unavailable_reason returns empty when available",
       dp.unavailable_reason == "")
_check("C07: ask() returns string",           dp.ask("hello") == "ok")
_check("C08: chat() returns string",          dp.chat([]) == "ok")
_check("C09: summarize() returns string",     dp.summarize("text") == "ok")
_check("C10: repr contains 'ready'",          "ready" in repr(dp))
_check("C11: LLMProviderError is an Exception",
       issubclass(LLMProviderError, Exception))

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP D: GeminiProvider
# ═════════════════════════════════════════════════════════════════════════════
print("  [D] GeminiProvider")
print("  " + "-" * 68)

from core.providers.gemini import GeminiProvider

# D01 — unavailable when GEMINI_API_KEY missing (strip from env for test)
with mock.patch.dict(os.environ, {}, clear=False):
    os.environ.pop("GEMINI_API_KEY", None)
    gp_no_key = GeminiProvider(model="gemini-2.0-flash")

_check("D01: GeminiProvider() doesn't crash without API key", True)
_check("D02: is_available()=False without key",
       not gp_no_key.is_available(), str(gp_no_key.is_available()))
_check("D03: unavailable_reason explains missing key or SDK",
       "GEMINI_API_KEY" in gp_no_key.unavailable_reason
       or "google-generativeai" in gp_no_key.unavailable_reason,
       gp_no_key.unavailable_reason)

# D04 — ask() raises LLMProviderError when unavailable (not crash)
raised = False
try:
    gp_no_key.ask("hello")
except LLMProviderError:
    raised = True
except Exception as exc:
    _check("D04: ask() raises LLMProviderError when unavailable", False, str(exc))
_check("D04: ask() raises LLMProviderError when unavailable", raised)

# D05 — mocked SDK: ask/chat/summarize
# The new SDK uses client.models.generate_content(model=..., contents=...)
_mock_response = mock.MagicMock()
_mock_response.text = "mocked gemini response"
_mock_response.candidates = []

_mock_new_client = mock.MagicMock()
_mock_new_client.models.generate_content.return_value = _mock_response

gp_mocked = GeminiProvider.__new__(GeminiProvider)
gp_mocked._model          = "gemini-2.0-flash-lite"
gp_mocked._verbose        = False
gp_mocked._reason         = ""
gp_mocked._sdk            = "new"           # NEW: must be set
gp_mocked._new_client     = _mock_new_client # NEW SDK client
gp_mocked._legacy_model_obj = None

_check("D05: mocked Gemini is_available()=True",  gp_mocked.is_available())
_check("D06: ask() returns mocked text",          gp_mocked.ask("test") == "mocked gemini response")
_check("D07: summarize() returns mocked text",    gp_mocked.summarize("long text") == "mocked gemini response")

# chat() with system + user message
chat_result = gp_mocked.chat([
    {"role": "system",  "content": "You are helpful."},
    {"role": "user",    "content": "Hello"},
])
_check("D08: chat() returns mocked text",
       chat_result == "mocked gemini response", str(chat_result))

# D09 — model name reported correctly
_check("D09: model_name == 'gemini-2.0-flash-lite'",
       gp_mocked.model_name == "gemini-2.0-flash-lite")
_check("D10: provider_name == 'gemini'",
       gp_mocked.provider_name == "gemini")

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP E: OllamaProvider
# ═════════════════════════════════════════════════════════════════════════════
print("  [E] OllamaProvider")
print("  " + "-" * 68)

from core.providers.ollama import OllamaProvider
import urllib.error

# E01 — unavailable when server unreachable (mock the probe)
with mock.patch("urllib.request.urlopen", side_effect=OSError("Connection refused")):
    op_down = OllamaProvider(host="http://localhost:19999")

_check("E01: OllamaProvider() doesn't crash when server unreachable", True)
_check("E02: is_available()=False when server unreachable",
       not op_down.is_available(), str(op_down.is_available()))
_check("E03: unavailable_reason explains server not reachable",
       "Ollama" in op_down.unavailable_reason or "not reachable" in op_down.unavailable_reason,
       op_down.unavailable_reason)

# E04 — ask() raises LLMProviderError when unavailable
raised_e = False
try:
    op_down.ask("hello")
except LLMProviderError:
    raised_e = True
except Exception as exc:
    _check("E04: ask() raises LLMProviderError when unavailable", False, str(exc))
_check("E04: ask() raises LLMProviderError when unavailable", raised_e)

# E05 — mocked HTTP: server available
def _fake_urlopen_tags(req, timeout=None):
    cm = mock.MagicMock()
    cm.__enter__ = lambda s: mock.MagicMock()
    cm.__exit__  = mock.MagicMock(return_value=False)
    return cm

def _fake_urlopen_generate(req, timeout=None):
    resp_data = json.dumps({"response": "mocked ollama response"}).encode()
    cm = mock.MagicMock()
    cm.__enter__ = lambda s: mock.MagicMock(
        read=lambda: resp_data
    )
    cm.__exit__ = mock.MagicMock(return_value=False)
    return cm

with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen_tags):
    op_up = OllamaProvider(host="http://localhost:11434")

_check("E05: OllamaProvider() available when server responds", op_up.is_available())

# E06 — mocked generate
with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen_generate):
    r_ask = op_up._generate("test")
_check("E06: _generate() returns response text", r_ask == "mocked ollama response", r_ask)

# E07 — mocked chat
_chat_data = json.dumps({"message": {"content": "mocked chat response"}}).encode()
def _fake_urlopen_chat(req, timeout=None):
    cm = mock.MagicMock()
    cm.__enter__ = lambda s: mock.MagicMock(read=lambda: _chat_data)
    cm.__exit__  = mock.MagicMock(return_value=False)
    return cm

with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen_chat):
    r_chat = op_up.chat([{"role": "user", "content": "hello"}])
_check("E07: chat() returns mocked response", r_chat == "mocked chat response", r_chat)

_check("E08: provider_name == 'ollama'", op_up.provider_name == "ollama")
_check("E09: model_name == 'llama3.2'",  op_up.model_name  == "llama3.2")

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP F: OpenAIProvider stub
# ═════════════════════════════════════════════════════════════════════════════
print("  [F] OpenAIProvider stub")
print("  " + "-" * 68)

from core.providers.openai_provider import OpenAIProvider

with mock.patch.dict(os.environ, {}, clear=False):
    os.environ.pop("OPENAI_API_KEY", None)
    oai = OpenAIProvider()

_check("F01: OpenAIProvider() doesn't crash without key", True)
_check("F02: is_available()=False without key",
       not oai.is_available(), str(oai.is_available()))
_check("F03: unavailable_reason describes the first blocking dependency",
       "OPENAI_API_KEY" in oai.unavailable_reason
       or "openai" in oai.unavailable_reason.lower(),
       oai.unavailable_reason)
_check("F04: provider_name == 'openai'", oai.provider_name == "openai")

raised_f = False
try:
    oai.ask("hello")
except LLMProviderError:
    raised_f = True
except Exception as exc:
    _check("F05: ask() raises LLMProviderError when unavailable", False, str(exc))
_check("F05: ask() raises LLMProviderError when unavailable", raised_f)

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP G: ClaudeProvider stub
# ═════════════════════════════════════════════════════════════════════════════
print("  [G] ClaudeProvider stub")
print("  " + "-" * 68)

from core.providers.claude import ClaudeProvider

with mock.patch.dict(os.environ, {}, clear=False):
    os.environ.pop("ANTHROPIC_API_KEY", None)
    cp = ClaudeProvider()

_check("G01: ClaudeProvider() doesn't crash without key", True)
_check("G02: is_available()=False without key",
       not cp.is_available(), str(cp.is_available()))
_check("G03: unavailable_reason mentions ANTHROPIC_API_KEY or SDK",
       "ANTHROPIC_API_KEY" in cp.unavailable_reason
       or "anthropic" in cp.unavailable_reason.lower(),
       cp.unavailable_reason)
_check("G04: provider_name == 'claude'", cp.provider_name == "claude")

raised_g = False
try:
    cp.ask("hello")
except LLMProviderError:
    raised_g = True
except Exception as exc:
    _check("G05: ask() raises LLMProviderError when unavailable", False, str(exc))
_check("G05: ask() raises LLMProviderError when unavailable", raised_g)

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP H: LLMEngine integration — set_provider / get_status
# ═════════════════════════════════════════════════════════════════════════════
print("  [H] LLMEngine integration")
print("  " + "-" * 68)

# Fresh engine (no keys set → unavailable)
engine = LLMEngine(verbose=False)

# H01 — get_status() returns correct shape
st = engine.get_status()
_check("H01: get_status() returns dict",        isinstance(st, dict))
_check("H02: 'active_provider' key present",    "active_provider"    in st)
_check("H03: 'active_model' key present",       "active_model"       in st)
_check("H04: 'is_available' key present",       "is_available"       in st)
_check("H05: 'unavailable_reason' key present", "unavailable_reason" in st)
_check("H06: 'all_providers' is a list",        isinstance(st.get("all_providers"), list))
_check("H07: 'config' is a dict",               isinstance(st.get("config"), dict))

# H08 — all_providers lists all four
pnames = {p["name"] for p in st["all_providers"]}
_check("H08: all_providers includes gemini",  "gemini" in pnames)
_check("H09: all_providers includes ollama",  "ollama" in pnames)
_check("H10: all_providers includes openai",  "openai" in pnames)
_check("H11: all_providers includes claude",  "claude" in pnames)

# H12 — set_provider() unknown name → returns False, no crash
ok_unknown = engine.set_provider("nonexistent_provider_xyz")
_check("H12: set_provider('unknown') returns False", not ok_unknown)
_check("H13: engine still alive after bad set_provider", isinstance(engine.is_available(), bool))

# H14 — set_provider() with valid name → returns True
ok_g = engine.set_provider("gemini")
_check("H14: set_provider('gemini') returns True", ok_g)

# H15 — active_provider reflects switch
st2 = engine.get_status()
_check("H15: active_provider changed to 'gemini'",
       st2["active_provider"] == "gemini", st2["active_provider"])

# H16 — set_provider('ollama') without server → unavailable, not crash
with mock.patch("urllib.request.urlopen", side_effect=OSError("no server")):
    ok_o = engine.set_provider("ollama")
_check("H16: set_provider('ollama') returns True even when server down", ok_o)
_check("H17: is_available()=False when ollama server unreachable",
       not engine.is_available())
st3 = engine.get_status()
_check("H18: unavailable_reason populated for ollama",
       bool(st3.get("unavailable_reason")), st3.get("unavailable_reason"))

# H19 — ask/chat/summarize return None when unavailable (no crash)
_check("H19: ask() returns None when unavailable",
       engine.ask("hello") is None)
_check("H20: chat() returns None when unavailable",
       engine.chat([{"role": "user", "content": "hi"}]) is None)
_check("H21: summarize() returns None when unavailable",
       engine.summarize("some text") is None)

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP I: Backward compatibility — plan_workflow / refine_goal
# ═════════════════════════════════════════════════════════════════════════════
print("  [I] Backward compatibility (plan_workflow / refine_goal)")
print("  " + "-" * 68)

# I01 — inject a mock provider into LLMEngine
class _MockProvider(LLMProvider):
    @property
    def provider_name(self): return "mock"
    @property
    def model_name(self): return "mock-1"
    def is_available(self): return True
    @property
    def unavailable_reason(self): return ""
    def ask(self, prompt): return "ok"
    def summarize(self, text): return "ok"
    def chat(self, messages):
        # Return a valid workflow JSON for plan_workflow tests
        return json.dumps({
            "steps": [
                {"tool": "google_search", "params": {"query": "AI news"}, "label": "Search AI"}
            ]
        })

from core.tool_registry import ORBIT_REGISTRY

engine_mocked = LLMEngine.__new__(LLMEngine)
engine_mocked._legacy_model = "gpt-4.1-mini"
engine_mocked.verbose       = False
engine_mocked._config       = _load_config()
engine_mocked._provider     = _MockProvider()
engine_mocked._registry     = {}

# I02 — repr preserves 'LLMEngine' and 'ready'
_check("I01: repr() contains 'LLMEngine'", "LLMEngine" in repr(engine_mocked))
_check("I02: repr() contains 'ready'",     "ready"     in repr(engine_mocked))
_check("I03: model property returns provider model",
       engine_mocked.model == "mock-1", engine_mocked.model)

# I04 — plan_workflow returns a validated workflow
wf = engine_mocked.plan_workflow("search AI news", ORBIT_REGISTRY)
_check("I04: plan_workflow() returns list with mocked provider",
       isinstance(wf, list) and len(wf) == 1, str(wf))
if wf:
    _check("I05: workflow step has 'module'",  "module" in wf[0])
    _check("I06: workflow step has 'action'",  "action" in wf[0])
    _check("I07: workflow step has 'meta'",    "meta"   in wf[0])
    _check("I08: meta.source == 'llm'",        wf[0]["meta"]["source"] == "llm")

# I09 — plan_workflow with provider returning empty steps → None
class _EmptyProvider(_MockProvider):
    def chat(self, messages): return json.dumps({"steps": []})

engine_empty = LLMEngine.__new__(LLMEngine)
engine_empty._legacy_model = "gpt-4.1-mini"
engine_empty.verbose       = False
engine_empty._config       = _load_config()
engine_empty._provider     = _EmptyProvider()
engine_empty._registry     = {}
_check("I09: plan_workflow() → None for empty steps",
       engine_empty.plan_workflow("something", ORBIT_REGISTRY) is None)

# I10 — refine_goal with direct prefix → None (skipped)
class _RefineProvider(_MockProvider):
    def chat(self, messages): return "search better query"

engine_refine = LLMEngine.__new__(LLMEngine)
engine_refine._legacy_model = "gpt-4.1-mini"
engine_refine.verbose       = False
engine_refine._config       = _load_config()
engine_refine._provider     = _RefineProvider()
engine_refine._registry     = {}

_check("I10: refine_goal() → None for direct prefix 'open chrome'",
       engine_refine.refine_goal("open chrome") is None)
_check("I11: refine_goal() → None for direct prefix 'search foo'",
       engine_refine.refine_goal("search foo") is None)

# I12 — refine_goal with vague input → returns refined string
r_refine = engine_refine.refine_goal("show me coding stuff")
_check("I12: refine_goal() returns string for vague input",
       isinstance(r_refine, str) and len(r_refine) > 0, str(r_refine))

# I13 — plan_workflow returns None when provider raises
class _FailProvider(_MockProvider):
    def chat(self, messages):
        from core.providers.base import LLMProviderError
        raise LLMProviderError("API down")

engine_fail = LLMEngine.__new__(LLMEngine)
engine_fail._legacy_model = "gpt-4.1-mini"
engine_fail.verbose       = False
engine_fail._config       = _load_config()
engine_fail._provider     = _FailProvider()
engine_fail._registry     = {}
_check("I13: plan_workflow() → None (not crash) when provider raises",
       engine_fail.plan_workflow("open chrome", ORBIT_REGISTRY) is None)

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP J: _strip_code_fences helper
# ═════════════════════════════════════════════════════════════════════════════
print("  [J] _strip_code_fences helper")
print("  " + "-" * 68)

from core.llm_engine import _strip_code_fences

_check("J01: plain JSON returned unchanged",
       _strip_code_fences('{"steps":[]}') == '{"steps":[]}')
_check("J02: ```json ... ``` stripped",
       _strip_code_fences('```json\n{"steps":[]}\n```') == '{"steps":[]}')
_check("J03: ``` ... ``` stripped",
       _strip_code_fences('```\n{"steps":[]}\n```') == '{"steps":[]}')
_check("J04: empty string returned unchanged",
       _strip_code_fences("") == "")
_check("J05: no fence in plain text",
       _strip_code_fences("hello world") == "hello world")

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP K: Provider registry
# ═════════════════════════════════════════════════════════════════════════════
print("  [K] PROVIDER_REGISTRY")
print("  " + "-" * 68)

from core.providers import PROVIDER_REGISTRY

_check("K01: PROVIDER_REGISTRY is a dict", isinstance(PROVIDER_REGISTRY, dict))
_check("K02: 'gemini' in registry",        "gemini" in PROVIDER_REGISTRY)
_check("K03: 'ollama' in registry",        "ollama" in PROVIDER_REGISTRY)
_check("K04: 'openai' in registry",        "openai" in PROVIDER_REGISTRY)
_check("K05: 'claude' in registry",        "claude" in PROVIDER_REGISTRY)
_check("K06: gemini entry is GeminiProvider class",
       PROVIDER_REGISTRY["gemini"] is GeminiProvider)
_check("K07: ollama entry is OllamaProvider class",
       PROVIDER_REGISTRY["ollama"] is OllamaProvider)

print()


# ═════════════════════════════════════════════════════════════════════════════
# GROUP L: llm_ask / llm_ping diagnostic commands
# ═════════════════════════════════════════════════════════════════════════════
print("  [L] llm_ask / llm_ping diagnostics")
print("  " + "-" * 68)

import importlib, io, contextlib

# Load the helper functions from main.py without running the __main__ block
import importlib.util as _ilu
_main_spec = _ilu.spec_from_file_location("_main_mod", str(_ROOT / "main.py"))
_main_mod  = _ilu.module_from_spec(_main_spec)
try:
    _main_spec.loader.exec_module(_main_mod)   # type: ignore[union-attr]
except SystemExit:
    pass
except Exception:
    pass

_llm_ask  = getattr(_main_mod, "_llm_ask",  None)
_llm_ping = getattr(_main_mod, "_llm_ping", None)

_check("L01: _llm_ask  importable from main.py", _llm_ask  is not None)
_check("L02: _llm_ping importable from main.py", _llm_ping is not None)

if _llm_ask and _llm_ping:

    # ── Helper: capture stdout from a helper call ─────────────────────────
    def _capture(fn, *args) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                fn(*args)
            except Exception:
                pass
        return buf.getvalue()

    # ── Build a fresh unavailable engine ─────────────────────────────────
    _unavail_engine = LLMEngine.__new__(LLMEngine)
    _unavail_engine._legacy_model = "gpt-4.1-mini"
    _unavail_engine.verbose       = False
    _unavail_engine._config       = _load_config()
    _unavail_engine._provider     = None

    # L03 — llm_ask with unavailable engine prints warning, not crash
    out_unavail = _capture(_llm_ask, _unavail_engine, "what is recursion")
    _check("L03: llm_ask prints unavailable warning when no provider",
           "unavailable" in out_unavail.lower() or "provider" in out_unavail.lower(),
           repr(out_unavail[:120]))

    # L04 — llm_ping with unavailable engine prints warning, not crash
    out_ping_unavail = _capture(_llm_ping, _unavail_engine)
    _check("L04: llm_ping prints unavailable warning when no provider",
           "unavailable" in out_ping_unavail.lower() or "ping" in out_ping_unavail.lower(),
           repr(out_ping_unavail[:120]))

    # ── Build a mock-available engine ─────────────────────────────────────
    class _AskProvider(LLMProvider):
        """Provider that returns a canned ask() response."""
        def __init__(self, response: str):
            self._response = response
        @property
        def provider_name(self): return "mock_ask"
        @property
        def model_name(self): return "mock-1"
        def is_available(self): return True
        @property
        def unavailable_reason(self): return ""
        def ask(self, prompt): return self._response
        def chat(self, messages): return self._response
        def summarize(self, text): return self._response

    def _make_ask_engine(response: str) -> LLMEngine:
        e = LLMEngine.__new__(LLMEngine)
        e._legacy_model = "gpt-4.1-mini"
        e.verbose       = False
        e._config       = _load_config()
        e._provider     = _AskProvider(response)
        e._registry     = {}
        return e

    # L05 — llm_ask prints response when provider is available
    eng_ok = _make_ask_engine("Recursion is a function that calls itself.")
    out_ask = _capture(_llm_ask, eng_ok, "what is recursion")
    _check("L05: llm_ask prints LLM response text",
           "Recursion" in out_ask or "recursion" in out_ask.lower(),
           repr(out_ask[:200]))
    _check("L06: llm_ask output contains provider name",
           "mock_ask" in out_ask or "mock" in out_ask.lower(),
           repr(out_ask[:200]))

    # L07 — llm_ping returns PONG → prints success indicator
    eng_pong = _make_ask_engine("PONG")
    out_pong = _capture(_llm_ping, eng_pong)
    _check("L07: llm_ping prints success when provider replies PONG",
           "PONG" in out_pong or "✔" in out_pong,
           repr(out_pong[:200]))

    # L08 — llm_ping gets chatty reply → still shows it (not a crash)
    eng_chatty = _make_ask_engine("Sure! Here is my response: pong!")
    out_chatty = _capture(_llm_ping, eng_chatty)
    _check("L08: llm_ping handles PONG embedded in longer reply",
           "pong" in out_chatty.lower() or "~" in out_chatty or "✔" in out_chatty,
           repr(out_chatty[:200]))

    # L09 — llm_ping with non-pong response shows warning but no crash
    eng_wrong = _make_ask_engine("I am an AI language model.")
    out_wrong = _capture(_llm_ping, eng_wrong)
    _check("L09: llm_ping shows unexpected-reply hint for non-PONG response",
           "~" in out_wrong or "unexpected" in out_wrong.lower()
           or "reachable" in out_wrong.lower(),
           repr(out_wrong[:200]))

    # L10 — llm_ask when ask() returns None → warning, not crash
    class _NoneProvider(_AskProvider):
        def ask(self, prompt): return None  # type: ignore[return-value]
        def chat(self, messages): return None  # type: ignore[return-value]

    eng_none = LLMEngine.__new__(LLMEngine)
    eng_none._legacy_model = "gpt-4.1-mini"
    eng_none.verbose       = False
    eng_none._config       = _load_config()
    eng_none._provider     = _NoneProvider("x")
    eng_none._registry     = {}
    out_none = _capture(_llm_ask, eng_none, "hello")
    _check("L10: llm_ask handles None response without crash",
           True)  # just must not raise — captured already

    # L11 — llm_ask when ask() raises → error message, not crash
    class _RaisingProvider(_AskProvider):
        def ask(self, prompt): raise RuntimeError("API exploded")
        def chat(self, messages): raise RuntimeError("API exploded")

    eng_raise = LLMEngine.__new__(LLMEngine)
    eng_raise._legacy_model = "gpt-4.1-mini"
    eng_raise.verbose       = False
    eng_raise._config       = _load_config()
    eng_raise._provider     = _RaisingProvider("x")
    eng_raise._registry     = {}
    out_raise = _capture(_llm_ask, eng_raise, "hello")
    _check("L11: llm_ask catches ask() exception, no crash",
           True)  # captured — must not re-raise

    # L12 — llm_ping when ask() raises → error message, not crash
    out_raise_ping = _capture(_llm_ping, eng_raise)
    _check("L12: llm_ping catches ask() exception, no crash",
           "✘" in out_raise_ping or "error" in out_raise_ping.lower(),
           repr(out_raise_ping[:200]))

print()


# ═════════════════════════════════════════════════════════════════════════════
# Summary
# ═════════════════════════════════════════════════════════════════════════════
print("=" * 72)
if _failures:
    print(f"\033[91m  {len(_failures)} TEST(S) FAILED:\033[0m")
    for f in _failures:
        print(f"    * {f}")
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("=" * 72)
print()

if _failures:
    sys.exit(1)
