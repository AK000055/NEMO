"""
ORBIT — Minimal direct GeminiProvider test.

Usage:
    python test_gemini_direct.py

Expected output (when key is valid and quota is available):
    PONG

This script bypasses LLMEngine entirely and tests the provider raw.
"""
from __future__ import annotations
import sys
from pathlib import Path

# Ensure project root on path
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Load .env
from dotenv import load_dotenv
load_dotenv()

# ── SDK detection ──────────────────────────────────────────────────────────
from core.providers.gemini import GeminiProvider, _NEW_SDK, _LEGACY_SDK

print("=" * 60)
print("  GeminiProvider — minimal direct test")
print("=" * 60)
print(f"  NEW SDK available    : {_NEW_SDK}   (google-genai)")
print(f"  LEGACY SDK available : {_LEGACY_SDK} (google-generativeai)")
print()

# ── Instantiate ────────────────────────────────────────────────────────────
provider = GeminiProvider(model="gemini-2.0-flash", verbose=True)

print()
print(f"  SDK selected    : {provider._sdk}")
print(f"  is_available()  : {provider.is_available()}")
print(f"  model_name      : {provider.model_name}")

if not provider.is_available():
    print(f"  unavailable_reason: {provider.unavailable_reason}")
    print()
    print("  [SKIP] Provider unavailable — cannot test.")
    sys.exit(0)

# ── debug_info() ───────────────────────────────────────────────────────────
info = provider.debug_info()
print()
print("  debug_info():")
for k, v in info.items():
    print(f"    {k:<25} : {v}")

# ── Live call ──────────────────────────────────────────────────────────────
print()
print("  Calling provider.ask('Reply only with the word PONG')…")

try:
    result = provider.ask("Reply only with the word PONG")
    print()
    print(f"  Result : {result!r}")
    if result and "PONG" in result.upper():
        print("  STATUS : PASS [OK]")
    else:
        print("  STATUS : UNEXPECTED RESPONSE")
except Exception as exc:
    print(f"  ERROR  : {exc}")
    print("  STATUS : FAIL [X]")

print()
print("=" * 60)
