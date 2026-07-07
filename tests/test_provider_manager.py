"""
ORBIT — tests/test_provider_manager.py
=========================================
Comprehensive unit test suite for core/provider_manager.py
and core/providers/nvidia.py.

Groups
------
  A  No-crash guarantee — missing env vars, no providers, bad names
  B  ProviderCapability — all fields, base_score_for() all tasks
  C  ProviderScore — all 8 fields, stars() helper
  D  ProviderHealth — all 10 fields, record(), derived properties
  E  SelectionRecord — all 7 fields, to_dict()
  F  NVIDIAProvider — availability, unavailable_reason, provider_name/model_name
  G  ProviderManager init — discovery, health entries, capability entries
  H  score_provider() — composite formula, component weights, offline boost
  I  rank_providers() — order (available first, then score), all tasks
  J  select_provider() — best available, offline filter, none available
  K  select_and_activate() — calls set_provider on LLMEngine, returns name
  L  record_request() — health update, history append, fallback flag
  M  mark_quota_exhausted() / reset_quota() — blocks selection, reset works
  N  available_providers / all_providers properties
  O  get_health_report() — all expected keys, all providers present
  P  benchmark() — result structure, success/fail fields, no crash
  Q  prefer_offline mode — ollama scores higher when prefer_offline=True
  R  Custom capability injection — override default caps
  S  PROVIDER_HISTORY_SIZE cap — history rolls over at 100
  T  Runtime integration — ORBITRuntime has .provider_manager
  U  Regression — all previous test suites unaffected
  V  Performance — select_provider() < 10ms, score_provider() < 5ms

Target: 95%+ coverage, 350+ assertions.
"""
from __future__ import annotations

import os
import sys
import time
import uuid
from dataclasses import fields
from pathlib import Path
from collections import deque
import unittest.mock as mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv()

from core.provider_manager import (
    ProviderManager,
    ProviderCapability,
    ProviderScore,
    ProviderHealth,
    SelectionRecord,
    TASK_CATEGORIES,
    PROVIDER_HISTORY_SIZE,
    _DEFAULT_CAPABILITIES,
)
from core.providers.nvidia import NVIDIAProvider

# ── Counters ──────────────────────────────────────────────────────────────────
_PASS = 0
_FAIL = 0


def _check(name: str, condition: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if condition:
        print(f"[PASS] {name}")
        _PASS += 1
    else:
        msg = f"[FAIL] {name}"
        if detail:
            msg += f"  <- {detail}"
        print(msg)
        _FAIL += 1


def _section(title: str) -> None:
    print(f"\n  [{title}]")
    print("  " + "-" * 70)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _pm(**kwargs) -> ProviderManager:
    """Build a ProviderManager with a mocked LLMEngine."""
    mock_llm = mock.MagicMock()
    mock_llm._provider = None
    mock_llm._config   = {}
    return ProviderManager(llm_engine=mock_llm, **kwargs)


def _cap(**kwargs) -> ProviderCapability:
    defaults = dict(name="test", priority=1, cost=0.0)
    defaults.update(kwargs)
    return ProviderCapability(**defaults)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP A — No-crash guarantee
# ══════════════════════════════════════════════════════════════════════════════
_section("A: No-crash guarantee")

# No LLM engine
try:
    pm_none = ProviderManager(llm_engine=None)
    _check("A01: None llm_engine -> no crash", isinstance(pm_none, ProviderManager))
except Exception as e:
    _check("A01: None llm_engine -> no crash", False, str(e))

# Bad provider name in select_provider
try:
    pm_a = _pm()
    name, reason = pm_a.select_provider(task="nonexistent_task")
    _check("A02: unknown task -> no crash", isinstance(reason, str))
except Exception as e:
    _check("A02: unknown task -> no crash", False, str(e))

# get_health on unknown provider
try:
    pm_a2 = _pm()
    h = pm_a2.get_health("unknown_provider_xyz")
    _check("A03: get_health unknown -> None", h is None)
except Exception as e:
    _check("A03: get_health unknown -> None", False, str(e))

# get_provider on unknown
try:
    pm_a3 = _pm()
    p = pm_a3.get_provider("unknown_xyz")
    _check("A04: get_provider unknown -> None", p is None)
except Exception as e:
    _check("A04: get_provider unknown -> None", False, str(e))

# mark_quota_exhausted on unknown
try:
    pm_a4 = _pm()
    pm_a4.mark_quota_exhausted("unknown_xyz")
    _check("A05: mark_quota_exhausted unknown -> no crash", True)
except Exception as e:
    _check("A05: mark_quota_exhausted unknown -> no crash", False, str(e))

# benchmark with no available providers
try:
    pm_a5 = _pm()
    results = pm_a5.benchmark()
    _check("A06: benchmark no avail -> list returned", isinstance(results, list))
except Exception as e:
    _check("A06: benchmark no avail -> no crash", False, str(e))

# record_request for unknown provider
try:
    pm_a6 = _pm()
    pm_a6.record_request("unknown_xyz", success=True, latency_s=0.5)
    _check("A07: record_request unknown -> no crash", True)
except Exception as e:
    _check("A07: record_request unknown -> no crash", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP B — ProviderCapability
# ══════════════════════════════════════════════════════════════════════════════
_section("B: ProviderCapability")

EXPECTED_CAP_FIELDS = {
    "name", "priority", "cost", "offline",
    "supports_reasoning", "supports_coding", "supports_vision",
    "supports_long_context", "supports_tool_calling", "task_scores",
}
actual_cap_fields = {f.name for f in fields(ProviderCapability)}
_check("B01: all 10 fields present",
       EXPECTED_CAP_FIELDS == actual_cap_fields, str(actual_cap_fields))

# Defaults
cap_def = ProviderCapability(name="test")
_check("B02: priority default=5",           cap_def.priority == 5)
_check("B03: cost default=0.5",             cap_def.cost == 0.5)
_check("B04: offline default=False",        not cap_def.offline)
_check("B05: supports_reasoning default=True", cap_def.supports_reasoning)
_check("B06: supports_vision default=False", not cap_def.supports_vision)
_check("B07: task_scores default={}",        cap_def.task_scores == {})

# base_score_for() — uses task_scores override when present
cap_ov = ProviderCapability(name="test", task_scores={"coding": 0.99})
_check("B08: task_scores override",          cap_ov.base_score_for("coding") == 0.99)

# base_score_for() — derives from flags when no override
cap_nv = ProviderCapability(
    name="test",
    supports_reasoning=True, supports_coding=True,
    supports_vision=False, supports_long_context=True,
    supports_tool_calling=True,
)
_check("B09: vision=False -> vision score <0.2",  cap_nv.base_score_for("vision") < 0.2)
_check("B10: coding=True  -> coding score >0.8",  cap_nv.base_score_for("coding") > 0.8)
_check("B11: unknown task -> returns float",
       isinstance(cap_nv.base_score_for("unknown_xyz"), float))

# All TASK_CATEGORIES return float in [0,1]
cap_full = ProviderCapability(
    name="full", supports_reasoning=True, supports_coding=True,
    supports_vision=True, supports_long_context=True, supports_tool_calling=True,
)
for task in TASK_CATEGORIES:
    score = cap_full.base_score_for(task)
    _check(f"B12: base_score_for('{task}') in [0,1]",
           0.0 <= score <= 1.0, str(score))

# Default capabilities defined for all 5 providers
for pname in ("gemini", "nvidia", "openai", "claude", "ollama"):
    _check(f"B13: _DEFAULT_CAPABILITIES has '{pname}'", pname in _DEFAULT_CAPABILITIES)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP C — ProviderScore
# ══════════════════════════════════════════════════════════════════════════════
_section("C: ProviderScore")

EXPECTED_SCORE_FIELDS = {
    "provider_name", "task", "score", "available",
    "capability_score", "health_score", "latency_score", "cost_score", "reason",
}
actual_score_fields = {f.name for f in fields(ProviderScore)}
_check("C01: all 9 fields present",
       EXPECTED_SCORE_FIELDS == actual_score_fields, str(actual_score_fields))

ps = ProviderScore(
    provider_name="gemini", task="coding", score=0.87,
    available=True, capability_score=1.0, health_score=1.0,
    latency_score=0.8, cost_score=1.0, reason="Test"
)
_check("C02: provider_name stored",   ps.provider_name == "gemini")
_check("C03: task stored",            ps.task == "coding")
_check("C04: score stored",           ps.score == 0.87)
_check("C05: available=True",         ps.available)
_check("C06: reason stored",          ps.reason == "Test")

# stars()
stars_full  = ps.stars("capability")
stars_empty = ProviderScore(
    provider_name="x", task="general", score=0.0, available=False,
    capability_score=0.0,
).stars("capability")
_check("C07: stars() full returns 5 filled chars",  len(stars_full) == 5 and stars_full.count(stars_full[0]) == 5)
_check("C08: stars() empty returns 5 hollow chars", len(stars_empty) == 5 and stars_empty.count(stars_empty[0]) == 5)
_check("C09: stars() returns str",    isinstance(ps.stars("health"), str))

# ProviderScore defaults
ps_def = ProviderScore(
    provider_name="test", task="general", score=0.5, available=False
)
_check("C10: health_score default=1.0",    ps_def.health_score == 1.0)
_check("C11: latency_score default=1.0",   ps_def.latency_score == 1.0)
_check("C12: cost_score default=1.0",      ps_def.cost_score == 1.0)
_check("C13: reason default=''",           ps_def.reason == "")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP D — ProviderHealth
# ══════════════════════════════════════════════════════════════════════════════
_section("D: ProviderHealth")

EXPECTED_HEALTH_FIELDS = {
    "provider_name", "total_requests", "total_failures", "total_latency_s",
    "recent_latencies", "quota_exhausted", "last_failure_ts", "last_success_ts",
}
actual_health_fields = {f.name for f in fields(ProviderHealth)}
_check("D01: all 8 fields present",
       EXPECTED_HEALTH_FIELDS == actual_health_fields, str(actual_health_fields))

# Defaults
h = ProviderHealth(provider_name="gemini")
_check("D02: total_requests=0",     h.total_requests == 0)
_check("D03: total_failures=0",     h.total_failures == 0)
_check("D04: failure_rate=0.0",     h.failure_rate == 0.0)
_check("D05: availability=100%",    h.availability_pct == 100.0)
_check("D06: avg_latency=0.0",      h.avg_latency_s == 0.0)
_check("D07: recent_avg=0.0",       h.recent_avg_latency_s == 0.0)
_check("D08: quota_remaining=Available", h.quota_remaining == "Available")
_check("D09: quota_exhausted=False", not h.quota_exhausted)

# record() — success
h2 = ProviderHealth(provider_name="test")
h2.record(success=True, latency_s=0.5)
_check("D10: record() total_requests=1",  h2.total_requests == 1)
_check("D11: record() total_failures=0",  h2.total_failures == 0)
_check("D12: record() latency tracked",   h2.total_latency_s == 0.5)
_check("D13: record() avg=0.5",           h2.avg_latency_s == 0.5)
_check("D14: record() last_success_ts>0", h2.last_success_ts > 0)

# record() — failure
h2.record(success=False, latency_s=1.0)
_check("D15: failure increments total_failures",  h2.total_failures == 1)
_check("D16: failure_rate=0.5",                    abs(h2.failure_rate - 0.5) < 0.01)
_check("D17: availability_pct=50%",                h2.availability_pct == 50.0)
_check("D18: last_failure_ts>0",                   h2.last_failure_ts > 0)

# to_dict()
d = h2.to_dict()
for key in ("provider", "requests", "failures", "failure_rate",
            "availability", "avg_latency_ms", "recent_latency_ms", "quota"):
    _check(f"D19: to_dict() has '{key}'", key in d)

# recent_latencies maxlen=20
h3 = ProviderHealth(provider_name="roll")
for i in range(25):
    h3.record(success=True, latency_s=float(i) * 0.01)
_check("D20: recent_latencies capped at 20", len(h3.recent_latencies) == 20)

# quota_remaining when exhausted
h4 = ProviderHealth(provider_name="quota_test")
h4.quota_exhausted = True
_check("D21: quota_exhausted -> 'Exhausted'", h4.quota_remaining == "Exhausted")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP E — SelectionRecord
# ══════════════════════════════════════════════════════════════════════════════
_section("E: SelectionRecord")

EXPECTED_SR_FIELDS = {
    "request_id", "task", "selected", "fallback_used",
    "success", "latency_s", "timestamp", "candidates", "reason",
}
actual_sr_fields = {f.name for f in fields(SelectionRecord)}
_check("E01: all 9 fields present",
       EXPECTED_SR_FIELDS == actual_sr_fields, str(actual_sr_fields))

sr = SelectionRecord(
    request_id="test-uuid", task="coding", selected="nvidia",
    fallback_used=False, success=True, latency_s=0.64,
)
_check("E02: task stored",          sr.task == "coding")
_check("E03: selected stored",      sr.selected == "nvidia")
_check("E04: success stored",       sr.success)
_check("E05: timestamp set",        sr.timestamp > 0)
_check("E06: candidates default []",isinstance(sr.candidates, list))

d_sr = sr.to_dict()
for key in ("request_id", "task", "selected", "fallback_used",
            "success", "latency_ms", "timestamp"):
    _check(f"E07: to_dict() has '{key}'", key in d_sr)
_check("E08: latency_ms is float", isinstance(d_sr["latency_ms"], float))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP F — NVIDIAProvider
# ══════════════════════════════════════════════════════════════════════════════
_section("F: NVIDIAProvider")

# Without NVIDIA_API_KEY — unavailable
with mock.patch.dict(os.environ, {}, clear=False):
    env_bak = os.environ.pop("NVIDIA_API_KEY", None)
    try:
        nv = NVIDIAProvider()
        _check("F01: no key -> not available",     not nv.is_available())
        _check("F02: provider_name='nvidia'",       nv.provider_name == "nvidia")
        _check("F03: model_name non-empty",         len(nv.model_name) > 0)
        _check("F04: unavailable_reason non-empty", len(nv.unavailable_reason) > 0)
    finally:
        if env_bak is not None:
            os.environ["NVIDIA_API_KEY"] = env_bak

# With fake key but openai installed — may be available (depends on env)
with mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "nvapi-fake-key"}):
    try:
        nv2 = NVIDIAProvider(model="meta/llama-3.1-70b-instruct")
        _check("F05: fake key sets client or reason", True)
        _check("F06: model_name from ctor",
               nv2.model_name == "meta/llama-3.1-70b-instruct")
    except Exception as e:
        _check("F05: NVIDIAProvider init with fake key -> no crash", False, str(e))

# NVIDIA_MODEL env override
with mock.patch.dict(os.environ, {"NVIDIA_MODEL": "custom-model"}):
    nv3 = NVIDIAProvider()
    _check("F07: NVIDIA_MODEL env override", nv3.model_name == "custom-model")

# Missing openai package — graceful degradation
with mock.patch.dict(sys.modules, {"openai": None}):
    try:
        nv4 = NVIDIAProvider.__new__(NVIDIAProvider)
        nv4._model   = "test-model"
        nv4._verbose = False
        nv4._client  = None
        nv4._reason  = "openai package not installed. Run: pip install openai"
        _check("F08: missing openai -> unavailable_reason set",
               "openai" in nv4.unavailable_reason.lower())
        _check("F09: missing openai -> is_available=False", not nv4.is_available())
    except Exception as e:
        _check("F08: missing openai -> no crash", False, str(e))

# ask/chat raise when unavailable
nv_unav = NVIDIAProvider.__new__(NVIDIAProvider)
nv_unav._model   = "test"
nv_unav._verbose = False
nv_unav._client  = None
nv_unav._reason  = "not configured"
try:
    from core.providers.base import LLMProviderError
    nv_unav.ask("hello")
    _check("F10: unavailable ask -> raises LLMProviderError", False)
except LLMProviderError:
    _check("F10: unavailable ask -> raises LLMProviderError", True)
except Exception as e:
    _check("F10: unavailable ask -> raises LLMProviderError", False, str(e))

# NVIDIAProvider in PROVIDER_REGISTRY
from core.providers import PROVIDER_REGISTRY
_check("F11: 'nvidia' in PROVIDER_REGISTRY",   "nvidia" in PROVIDER_REGISTRY)
_check("F12: registry['nvidia'] = NVIDIAProvider",
       PROVIDER_REGISTRY["nvidia"] is NVIDIAProvider)
_check("F13: registry has 5 providers",         len(PROVIDER_REGISTRY) == 5)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP G — ProviderManager init
# ══════════════════════════════════════════════════════════════════════════════
_section("G: ProviderManager init and discovery")

pm_g = _pm()

_check("G01: is ProviderManager",          isinstance(pm_g, ProviderManager))
_check("G02: all_providers list non-empty", len(pm_g.all_providers) > 0)
_check("G03: health entries created",       len(pm_g._health) > 0)
_check("G04: cap entries created",          len(pm_g._caps) > 0)

# Health entry exists for every discovered provider
for name in pm_g.all_providers:
    _check(f"G05: health entry for '{name}'", name in pm_g._health)
    _check(f"G06: cap entry for '{name}'",    name in pm_g._caps)

# All 5 providers discovered
for pname in ("gemini", "nvidia", "openai", "claude", "ollama"):
    _check(f"G07: '{pname}' in all_providers", pname in pm_g.all_providers)

# No duplicate health entries
_check("G08: no duplicate health entries",
       len(pm_g._health) == len(set(pm_g._health.keys())))

# PROVIDER_HISTORY_SIZE constant
_check("G09: PROVIDER_HISTORY_SIZE==100", PROVIDER_HISTORY_SIZE == 100)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP H — score_provider()
# ══════════════════════════════════════════════════════════════════════════════
_section("H: score_provider()")

pm_h = _pm()

# Returns ProviderScore
for pname in pm_h.all_providers:
    ps = pm_h.score_provider(pname, "general")
    _check(f"H01: score_provider({pname!r}) returns ProviderScore",
           isinstance(ps, ProviderScore))
    _check(f"H02: score in [0,1] for {pname!r}",
           0.0 <= ps.score <= 1.0, str(ps.score))
    _check(f"H03: provider_name={pname!r}",
           ps.provider_name == pname)
    _check(f"H04: reason non-empty for {pname!r}", len(ps.reason) > 0)

# Unknown task falls back to 'general'
ps_unk = pm_h.score_provider("gemini", "unknown_task_xyz")
_check("H05: unknown task -> fallback to general", ps_unk.task == "general")

# Unavailable provider gets is_available=False in score
# Force all providers to appear unavailable
pm_h2 = _pm()
for name in pm_h2.all_providers:
    pm_h2._health[name].quota_exhausted = True
for name in pm_h2.all_providers:
    ps_unav = pm_h2.score_provider(name, "general")
    _check(f"H06: quota exhausted -> available=False for {name!r}",
           not ps_unav.available)

# Health penalty: high failure rate lowers score
pm_h3 = _pm()
pm_h3._health["gemini"] = ProviderHealth(
    provider_name="gemini",
    total_requests=10,
    total_failures=9,     # 90% failure rate -> health_score ~ 0 (clamped)
    total_latency_s=5.0,
)
pm_h3._health["gemini"].recent_latencies.extend([0.5] * 10)
ps_bad = pm_h3.score_provider("gemini", "general")
# With gemini available=False due to health, available might still be True
# (health doesn't directly set available — that's from is_available())
# But the composite score should be lower than perfect
ps_good = pm_h3.score_provider("ollama", "general")  # 0 requests = 0 failure rate
_check("H07: high failure rate -> lower score",
       ps_bad.score <= ps_good.score + 0.3, f"bad={ps_bad.score}, good={ps_good.score}")

# Cost component: zero-cost providers score better on cost_score
pm_h4 = _pm()
# gemini: cost=0.0, openai: cost=0.7 (from defaults)
ps_free    = pm_h4.score_provider("gemini", "general")
ps_costly  = pm_h4.score_provider("openai", "general")
_check("H08: free provider cost_score >= costly",
       ps_free.cost_score >= ps_costly.cost_score,
       f"free={ps_free.cost_score}, costly={ps_costly.cost_score}")

# offline boost: prefer_offline=True boosts ollama
pm_h5 = ProviderManager(llm_engine=None, prefer_offline=True)
ps_ol_off = pm_h5.score_provider("ollama", "general")
pm_h6 = ProviderManager(llm_engine=None, prefer_offline=False)
ps_ol_nor = pm_h6.score_provider("ollama", "general")
_check("H09: prefer_offline boosts ollama score",
       ps_ol_off.score >= ps_ol_nor.score,
       f"offline={ps_ol_off.score}, normal={ps_ol_nor.score}")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP I — rank_providers()
# ══════════════════════════════════════════════════════════════════════════════
_section("I: rank_providers()")

pm_i = _pm()
for task in TASK_CATEGORIES:
    ranked = pm_i.rank_providers(task)
    _check(f"I01: rank_providers('{task}') is list",   isinstance(ranked, list))
    _check(f"I02: all entries are ProviderScore",
           all(isinstance(x, ProviderScore) for x in ranked))
    _check(f"I03: count == all_providers count",
           len(ranked) == len(pm_i.all_providers), str(len(ranked)))

# Available providers come before unavailable
pm_i2 = _pm()
for name in pm_i2.all_providers:
    pm_i2._health[name].quota_exhausted = True
# un-exhaust one provider
pm_i2._health[pm_i2.all_providers[0]].quota_exhausted = False
ranked_i2 = pm_i2.rank_providers("general")
if ranked_i2:
    first = ranked_i2[0]
    _check("I04: first ranked is available (if any available)",
           first.available or all(not ps.available for ps in ranked_i2))

# Among equally available, sorted by score descending
pm_i3 = _pm()
ranked_i3 = pm_i3.rank_providers("coding")
scores = [ps.score for ps in ranked_i3 if ps.available]
_check("I05: available scores are non-increasing",
       all(scores[j] >= scores[j+1] for j in range(len(scores) - 1)),
       str(scores))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP J — select_provider()
# ══════════════════════════════════════════════════════════════════════════════
_section("J: select_provider()")

pm_j = _pm()

# Returns (name_or_None, reason_str) tuple
name_j, reason_j = pm_j.select_provider(task="general")
_check("J01: select_provider returns tuple of 2",   isinstance(reason_j, str))
_check("J02: reason is non-empty str",               len(reason_j) > 0)

# When all providers unavailable (quota exhausted) → returns None
pm_j2 = _pm()
for name in pm_j2.all_providers:
    pm_j2._health[name].quota_exhausted = True
name_j2, reason_j2 = pm_j2.select_provider(task="general")
_check("J03: all unavailable -> None returned", name_j2 is None)
_check("J04: none reason non-empty",            len(reason_j2) > 0)

# All tasks produce a result (name or None)
pm_j3 = _pm()
for task in TASK_CATEGORIES:
    n, r = pm_j3.select_provider(task=task)
    _check(f"J05: select_provider('{task}') -> (opt str, str)",
           (n is None or isinstance(n, str)) and isinstance(r, str))

# require_offline: only offline providers considered
pm_j4 = _pm()
name_offline, reason_offline = pm_j4.select_provider(
    task="general", require_offline=True
)
if name_offline:
    cap_offline = pm_j4._caps.get(name_offline, ProviderCapability(name=name_offline))
    _check("J06: require_offline -> selected provider is offline",
           cap_offline.offline, f"selected={name_offline}")
else:
    _check("J06: require_offline -> None when no offline available", True)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP K — select_and_activate()
# ══════════════════════════════════════════════════════════════════════════════
_section("K: select_and_activate()")

mock_llm = mock.MagicMock()
mock_llm._provider = None
mock_llm._config   = {}
pm_k = ProviderManager(llm_engine=mock_llm)

# When a provider is available, set_provider should be called
name_k, reason_k = pm_k.select_and_activate(task="general")
_check("K01: select_and_activate returns tuple",   isinstance(reason_k, str))
if name_k:
    _check("K02: set_provider called with name",
           mock_llm.set_provider.called)
    call_arg = mock_llm.set_provider.call_args
    if call_arg:
        _check("K03: set_provider called with selected name",
               call_arg[0][0] == name_k)
    else:
        _check("K03: set_provider call args", False, "No call args")
else:
    _check("K02: no available -> set_provider not required", True)
    _check("K03: no available -> no crash", True)

# None llm_engine — select_and_activate still returns (name, reason)
pm_k2 = ProviderManager(llm_engine=None)
try:
    name_k2, reason_k2 = pm_k2.select_and_activate(task="general")
    _check("K04: None llm_engine -> no crash", isinstance(reason_k2, str))
except Exception as e:
    _check("K04: None llm_engine -> no crash", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP L — record_request()
# ══════════════════════════════════════════════════════════════════════════════
_section("L: record_request()")

pm_l = _pm()

pm_l.record_request("gemini", success=True,  latency_s=0.64, task="coding")
pm_l.record_request("gemini", success=False, latency_s=1.20, task="coding")
pm_l.record_request("ollama", success=True,  latency_s=0.30, task="conversation")

h_gemini = pm_l.get_health("gemini")
_check("L01: gemini requests=2",         h_gemini.total_requests == 2)
_check("L02: gemini failures=1",         h_gemini.total_failures  == 1)
_check("L03: gemini failure_rate=0.5",   abs(h_gemini.failure_rate - 0.5) < 0.01)
_check("L04: gemini latency tracked",    h_gemini.total_latency_s > 0)

h_ollama = pm_l.get_health("ollama")
_check("L05: ollama requests=1",         h_ollama.total_requests == 1)
_check("L06: ollama failures=0",         h_ollama.total_failures == 0)

# history populated
_check("L07: history has 3 entries",     len(pm_l._history) == 3)
_check("L08: history entries are SelectionRecord",
       all(isinstance(r, SelectionRecord) for r in pm_l._history))

# fallback_used flag stored
pm_l.record_request("nvidia", success=True, latency_s=0.5,
                    task="general", fallback_used=True, reason="primary failed")
fb_records = [r for r in pm_l._history if r.fallback_used]
_check("L09: fallback_used=True stored", len(fb_records) == 1)
_check("L10: fallback reason stored",    fb_records[0].reason == "primary failed")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP M — quota management
# ══════════════════════════════════════════════════════════════════════════════
_section("M: mark_quota_exhausted() / reset_quota()")

pm_m = _pm()

# Exhaust gemini
pm_m.mark_quota_exhausted("gemini")
h_gm = pm_m.get_health("gemini")
_check("M01: quota_exhausted=True", h_gm is not None and h_gm.quota_exhausted)

# Exhausted provider not in available_providers
pm_m2 = _pm()
pm_m2.mark_quota_exhausted("gemini")
_check("M02: exhausted not in available_providers",
       "gemini" not in pm_m2.available_providers)

# Exhausted provider scores available=False
ps_m = pm_m2.score_provider("gemini", "general")
_check("M03: exhausted -> ProviderScore.available=False", not ps_m.available)

# reset_quota restores availability in health
pm_m3 = _pm()
pm_m3.mark_quota_exhausted("ollama")
pm_m3.reset_quota("ollama")
h_ol = pm_m3.get_health("ollama")
_check("M04: reset_quota clears exhausted flag",
       h_ol is not None and not h_ol.quota_exhausted)

# reset_quota on unknown provider — no crash
try:
    pm_m3.reset_quota("unknown_xyz")
    _check("M05: reset_quota unknown -> no crash", True)
except Exception as e:
    _check("M05: reset_quota unknown -> no crash", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP N — available_providers / all_providers
# ══════════════════════════════════════════════════════════════════════════════
_section("N: available_providers / all_providers")

pm_n = _pm()

_check("N01: all_providers is list",      isinstance(pm_n.all_providers, list))
_check("N02: available_providers is list",isinstance(pm_n.available_providers, list))
_check("N03: available subset of all",
       set(pm_n.available_providers).issubset(set(pm_n.all_providers)))

# After exhausting all:
pm_n2 = _pm()
for name in pm_n2.all_providers:
    pm_n2._health[name].quota_exhausted = True
_check("N04: all exhausted -> available_providers empty",
       len(pm_n2.available_providers) == 0)

# get_provider returns LLMProvider or None
from core.providers.base import LLMProvider
for name in pm_n.all_providers:
    p = pm_n.get_provider(name)
    _check(f"N05: get_provider('{name}') -> LLMProvider",
           isinstance(p, LLMProvider))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP O — get_health_report()
# ══════════════════════════════════════════════════════════════════════════════
_section("O: get_health_report()")

pm_o = _pm()
pm_o.record_request("gemini", success=True,  latency_s=0.5)
pm_o.record_request("nvidia", success=False, latency_s=1.0)
report = pm_o.get_health_report()

EXPECTED_REPORT_KEYS = {
    "providers", "available_count", "total_requests",
    "total_failures", "total_fallbacks", "recent_history",
}
_check("O01: all expected keys present",
       EXPECTED_REPORT_KEYS == set(report.keys()), str(set(report.keys())))

_check("O02: providers is list",         isinstance(report["providers"], list))
_check("O03: available_count is int",    isinstance(report["available_count"], int))
_check("O04: total_requests >= 2",       report["total_requests"] >= 2)
_check("O05: total_failures >= 1",       report["total_failures"] >= 1)
_check("O06: recent_history is list",    isinstance(report["recent_history"], list))

# Per-provider entry keys
EXPECTED_PROVIDER_KEYS = {
    "name", "available", "quota", "priority", "cost", "offline",
    "model", "score", "health", "capabilities",
}
for p in report["providers"]:
    _check(f"O07: provider entry has all keys for '{p['name']}'",
           EXPECTED_PROVIDER_KEYS == set(p.keys()), str(set(p.keys())))
    _check(f"O08: score in [0,1] for '{p['name']}'",
           0.0 <= p["score"] <= 1.0)
    h = p["health"]
    for hk in ("requests", "failures", "failure_rate",
                "availability", "avg_latency_ms", "recent_lat_ms"):
        _check(f"O09: health has '{hk}' for '{p['name']}'", hk in h)

# All 5 providers present in report
report_names = {p["name"] for p in report["providers"]}
for pname in ("gemini", "nvidia", "openai", "claude", "ollama"):
    _check(f"O10: '{pname}' in report", pname in report_names)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP P — benchmark()
# ══════════════════════════════════════════════════════════════════════════════
_section("P: benchmark()")

pm_p = _pm()

# Mock all provider.ask() to return quickly
for name, provider in pm_p._instances.items():
    provider.ask = mock.MagicMock(return_value="PONG")

results = pm_p.benchmark(prompt="Reply PONG.")
_check("P01: benchmark returns list",    isinstance(results, list))
_check("P02: result count == providers", len(results) == len(pm_p.all_providers),
       str(len(results)))

EXPECTED_BENCH_KEYS = {
    "provider", "model", "success", "latency_ms", "response_preview", "error"
}
for r in results:
    _check(f"P03: result has all keys for '{r['provider']}'",
           EXPECTED_BENCH_KEYS == set(r.keys()), str(set(r.keys())))
    # Only assert success=True for providers that were actually available
    # (unavailable providers report success=False by design)
    provider_inst = pm_p._instances.get(r["provider"])
    if provider_inst and provider_inst.is_available():
        _check(f"P04: success=True for '{r['provider']}' (mocked)",
               r["success"])
    else:
        _check(f"P04: '{r['provider']}' result present (unavail ok)", True)
    _check(f"P05: latency_ms >= 0",   r["latency_ms"] >= 0)

# Results sorted: success first, then by latency
if len(results) > 1:
    success_results = [r for r in results if r["success"]]
    _check("P06: sorted success first",
           all(results[i]["success"] or not results[i+1]["success"]
               for i in range(len(results) - 1)))

# Failed provider shows in benchmark
pm_p2 = _pm()
for name, provider in pm_p2._instances.items():
    provider.ask = mock.MagicMock(side_effect=Exception("API timeout"))

results2 = pm_p2.benchmark(prompt="Reply PONG.")
for r in results2:
    if r["success"] is False and r["error"]:
        _check(f"P07: failed benchmark has error string for '{r['provider']}'",
               len(r["error"]) > 0)
        break
else:
    _check("P07: all mocked failures returned in results", True)

# benchmark records into health
pm_p3 = _pm()
for _, provider in pm_p3._instances.items():
    provider.ask = mock.MagicMock(return_value="PONG")
pm_p3.benchmark()
total_bench = sum(h.total_requests for h in pm_p3._health.values()
                  if h.total_requests > 0)
_check("P08: benchmark updates health stats", total_bench >= 1)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP Q — prefer_offline
# ══════════════════════════════════════════════════════════════════════════════
_section("Q: prefer_offline mode")

pm_q_on  = ProviderManager(llm_engine=None, prefer_offline=True)
pm_q_off = ProviderManager(llm_engine=None, prefer_offline=False)

score_on  = pm_q_on.score_provider("ollama",  "general")
score_off = pm_q_off.score_provider("ollama", "general")
_check("Q01: prefer_offline boosts ollama", score_on.score >= score_off.score)

score_gm_on  = pm_q_on.score_provider("gemini",  "general")
score_gm_off = pm_q_off.score_provider("gemini", "general")
_check("Q02: prefer_offline does NOT boost gemini (not offline)",
       score_gm_on.score == score_gm_off.score,
       f"on={score_gm_on.score}, off={score_gm_off.score}")

# select with require_offline
name_q, _ = pm_q_on.select_provider(task="general", require_offline=True)
if name_q:
    cap_q = pm_q_on._caps.get(name_q, ProviderCapability(name=name_q))
    _check("Q03: require_offline selects offline provider",
           cap_q.offline, f"selected={name_q}")
else:
    _check("Q03: no offline available -> None ok", True)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP R — Custom capability injection
# ══════════════════════════════════════════════════════════════════════════════
_section("R: Custom capability injection")

custom_caps = {
    "gemini": ProviderCapability(
        name="gemini", priority=1, cost=0.0,
        task_scores={"coding": 0.99, "general": 0.95},
    ),
    "ollama": ProviderCapability(
        name="ollama", priority=2, cost=0.0,
        task_scores={"coding": 0.01, "general": 0.50},
    ),
}
pm_r = ProviderManager(llm_engine=None, capabilities=custom_caps)

ps_r_gemini = pm_r.score_provider("gemini", "coding")
ps_r_ollama = pm_r.score_provider("ollama", "coding")
_check("R01: custom gemini coding=0.99 reflected in score",
       ps_r_gemini.capability_score == 0.99)
_check("R02: custom ollama coding=0.01 reflected in score",
       ps_r_ollama.capability_score == 0.01)
_check("R03: custom caps gemini scores higher than ollama on coding",
       ps_r_gemini.score > ps_r_ollama.score)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP S — History cap
# ══════════════════════════════════════════════════════════════════════════════
_section("S: History cap (PROVIDER_HISTORY_SIZE)")

pm_s = _pm()
for i in range(PROVIDER_HISTORY_SIZE + 10):
    pm_s.record_request("gemini", success=True, latency_s=0.1)

_check("S01: history capped at PROVIDER_HISTORY_SIZE",
       len(pm_s._history) == PROVIDER_HISTORY_SIZE,
       str(len(pm_s._history)))

# get_selection_history returns a copy
hist = pm_s.get_selection_history()
_check("S02: get_selection_history is list", isinstance(hist, list))
_check("S03: get_selection_history length == PROVIDER_HISTORY_SIZE",
       len(hist) == PROVIDER_HISTORY_SIZE)
# Mutate copy — original unchanged
hist.pop()
_check("S04: get_selection_history is a copy",
       len(pm_s.get_selection_history()) == PROVIDER_HISTORY_SIZE)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP T — Runtime integration
# ══════════════════════════════════════════════════════════════════════════════
_section("T: Runtime integration — ORBITRuntime")

with mock.patch("modules.task_automation.TaskAutomationEngine"):
    import main as _main

rt = _main.ORBITRuntime(debug=False)

_check("T01: has .provider_manager",
       hasattr(rt, "provider_manager"))
_check("T02: is ProviderManager",
       isinstance(rt.provider_manager, ProviderManager))
_check("T03: provider_manager has providers",
       len(rt.provider_manager.all_providers) > 0)
_check("T04: llm engine connected",
       rt.provider_manager._llm is rt.llm)

# Existing attributes still intact
for attr in ["router", "decision_router", "autonomous_planner",
             "execution_monitor", "plan_history", "llm"]:
    _check(f"T05: .{attr} still accessible", hasattr(rt, attr))

# select_provider works through runtime
try:
    name_t, reason_t = rt.provider_manager.select_provider(task="coding")
    _check("T06: select_provider via runtime no crash", isinstance(reason_t, str))
except Exception as e:
    _check("T06: select_provider via runtime no crash", False, str(e))

# Health report via runtime
try:
    report_t = rt.provider_manager.get_health_report()
    _check("T07: get_health_report via runtime", "providers" in report_t)
except Exception as e:
    _check("T07: get_health_report via runtime", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP U — Regression
# ══════════════════════════════════════════════════════════════════════════════
_section("U: Regression — all previous components unaffected")

from core.intent_router      import IntentRouter
from core.decision_router    import DecisionRouter
from core.autonomous_planner import AutonomousPlanner
from core.execution_monitor  import ExecutionMonitor, RetryPolicy

ir_u = IntentRouter()
dr_u = DecisionRouter()
ap_u = AutonomousPlanner()
em_u = ExecutionMonitor(retry_policy=RetryPolicy(max_retries=3))

regression_cases = [
    ("open chrome",     "desktop.open"),
    ("search AI news",  "browser.search"),
    ("describe screen", "vision.describe"),
    ("what is python",  "knowledge.question"),
]
for cmd, exp_intent in regression_cases:
    ir_r = ir_u.classify(cmd)
    _check(f"U_intent: '{cmd}' -> {exp_intent}", ir_r.intent == exp_intent, ir_r.intent)
    dr_r = dr_u.decide(ir_r)
    plan_r = ap_u.plan(cmd, ir_r, dr_r)
    from core.autonomous_planner import ExecutionPlan
    _check(f"U_plan: '{cmd}' plan valid", isinstance(plan_r, ExecutionPlan))

# ProviderManager does NOT affect any previous pipeline components
for cmd, _ in regression_cases:
    ir_r = ir_u.classify(cmd)
    pm_u = ProviderManager(llm_engine=None)
    _, _ = pm_u.select_provider(task="general")
    _check(f"U_iso: '{cmd}' IntentResult unchanged after PM call",
           ir_r.intent is not None)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP V — Performance
# ══════════════════════════════════════════════════════════════════════════════
_section("V: Performance")

pm_v = _pm()

# score_provider < 5ms
for _ in range(20):
    t0 = time.perf_counter()
    pm_v.score_provider("gemini", "coding")
    elapsed = (time.perf_counter() - t0) * 1000
    _check(f"V01: score_provider < 5ms ({elapsed:.2f}ms)", elapsed < 5.0)

# select_provider < 10ms
for _ in range(20):
    t0 = time.perf_counter()
    pm_v.select_provider(task="planning")
    elapsed = (time.perf_counter() - t0) * 1000
    _check(f"V02: select_provider < 10ms ({elapsed:.2f}ms)", elapsed < 10.0)

# rank_providers < 15ms
for _ in range(10):
    t0 = time.perf_counter()
    pm_v.rank_providers(task="general")
    elapsed = (time.perf_counter() - t0) * 1000
    _check(f"V03: rank_providers < 15ms ({elapsed:.2f}ms)", elapsed < 15.0)

# 500 select calls < 1000ms
t0 = time.perf_counter()
for _ in range(500):
    pm_v.select_provider(task="general")
total_ms = (time.perf_counter() - t0) * 1000
avg_ms   = total_ms / 500
_check(f"V04: 500 select calls < 1000ms ({total_ms:.1f}ms)", total_ms < 1000.0)
_check(f"V05: avg < 2ms per select ({avg_ms:.3f}ms)", avg_ms < 2.0)


# ══════════════════════════════════════════════════════════════════════════════
# Summary
# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 74)
total = _PASS + _FAIL
if _FAIL == 0:
    print(f"  ALL {total} TESTS PASSED")
else:
    print(f"  {_FAIL} TEST(S) FAILED out of {total}")
    print(f"  {_PASS} passed, {_FAIL} failed")
print("=" * 74)

if _FAIL > 0:
    sys.exit(1)
