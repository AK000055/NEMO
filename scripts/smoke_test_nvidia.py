#!/usr/bin/env python3
"""
ORBIT — scripts/smoke_test_nvidia.py
=======================================
Operator smoke test for NVIDIA NIM live API connectivity.

PURPOSE
-------
This script sends a single live request to the NVIDIA NIM API and
reports the result. It is NOT a unit test and should NOT be run in CI.

Use it to:
  - Verify that NVIDIA_API_KEY is set and valid
  - Verify that a specific model is accessible on your account
  - Check latency from your deployment environment

REQUIREMENTS
------------
  NVIDIA_API_KEY must be set in the environment.
  openai >= 1.30.0 must be installed.

USAGE
-----
  # Basic test (default model):
  python scripts/smoke_test_nvidia.py

  # Test a specific model:
  python scripts/smoke_test_nvidia.py --model deepseek-ai/deepseek-r1

  # List registered models and exit:
  python scripts/smoke_test_nvidia.py --list-models

SECURITY
--------
  This script reads NVIDIA_API_KEY from the environment and never prints
  or logs its value. Always run from a secure terminal context.

  NEVER commit API keys to version control.
  NEVER hardcode API keys in this file.
"""
from __future__ import annotations

import argparse
import os
import sys
import time


def _print_header(title: str) -> None:
    w = 62
    print(f"\n{'─' * w}")
    print(f"  {title}")
    print(f"{'─' * w}")


def _print_ok(msg: str) -> None:
    print(f"  ✔  {msg}")


def _print_warn(msg: str) -> None:
    print(f"  ⚠  {msg}")


def _print_fail(msg: str) -> None:
    print(f"  ✘  {msg}")


def check_environment() -> bool:
    _print_header("Environment Check")
    api_key = os.environ.get("NVIDIA_API_KEY", "")
    if not api_key:
        _print_fail("NVIDIA_API_KEY is not set")
        print("  → Get a free key at: https://build.nvidia.com")
        return False

    # Check format without revealing value
    if api_key.startswith("nvapi-") and len(api_key) > 20:
        _print_ok(f"NVIDIA_API_KEY found (starts with nvapi-, length={len(api_key)})")
    else:
        _print_warn("NVIDIA_API_KEY format unexpected — may not be a valid NIM key")

    try:
        import openai
        _print_ok(f"openai SDK available: {openai.__version__}")
    except ImportError:
        _print_fail("openai package not installed — run: pip install openai")
        return False

    return True


def list_models() -> None:
    _print_header("Registered NVIDIA NIM Models")
    try:
        from core.models import MODEL_REGISTRY
        from core.models.builtin_models import register_builtin_models
        if len(MODEL_REGISTRY) == 0:
            register_builtin_models(MODEL_REGISTRY)
        models = MODEL_REGISTRY.list_by_provider("nvidia")
        for m in models:
            caps = ", ".join(sorted(c.name for c in m.capabilities))
            ctx  = f"{m.context_window // 1000}K" if m.context_window else "?"
            print(f"  [{m.priority}] {m.model_id}")
            print(f"       {m.display_name}")
            print(f"       ctx={ctx} | tools={'yes' if m.supports_tools else 'no'}")
            print(f"       caps: {caps}")
            print()
    except Exception as exc:
        _print_fail(f"Could not load model registry: {exc}")


def run_live_test(model_id: str) -> bool:
    _print_header(f"Live API Test — {model_id}")
    try:
        from core.providers.nvidia import NVIDIANIMProvider
    except ImportError as exc:
        _print_fail(f"Cannot import NVIDIANIMProvider: {exc}")
        return False

    provider = NVIDIANIMProvider(model=model_id, verbose=True)
    status = provider.get_status()
    print(f"  Health state    : {status['health_state']}")
    print(f"  Model           : {status['model']}")
    print(f"  API key present : {status['api_key_configured']}")
    # Note: key value is never printed by get_status()

    if not provider.is_available():
        _print_fail(f"Provider unavailable: {provider.unavailable_reason}")
        return False

    prompt = "Reply only with the word PONG."
    print(f"\n  Sending: {prompt!r}")
    t_start = time.monotonic()
    try:
        response = provider.ask(prompt)
        latency  = time.monotonic() - t_start
        print(f"  Response: {response!r}")
        print(f"  Latency:  {latency * 1000:.0f}ms")
        if "PONG" in response.upper():
            _print_ok("PING/PONG succeeded — NVIDIA NIM is reachable and responding")
            return True
        else:
            _print_warn(f"Unexpected response (expected PONG): {response!r}")
            return True  # Still a successful API call
    except Exception as exc:
        latency = time.monotonic() - t_start
        _print_fail(f"Request failed after {latency*1000:.0f}ms: {type(exc).__name__}: {exc}")
        return False


def main() -> None:
    parser = argparse.ArgumentParser(
        description="ORBIT NVIDIA NIM smoke test (operator use only)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--model",
        default="meta/llama-3.1-70b-instruct",
        help="NVIDIA NIM model ID to test (default: meta/llama-3.1-70b-instruct)",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="List all registered NVIDIA models and exit without making API calls",
    )
    args = parser.parse_args()

    # Add project root to path
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(script_dir)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    print("\nORBIT — NVIDIA NIM Smoke Test")
    print("(Operator use only — never run in CI)")

    if args.list_models:
        list_models()
        return

    env_ok = check_environment()
    if not env_ok:
        sys.exit(1)

    list_models()

    success = run_live_test(args.model)

    print()
    if success:
        print("✔  Smoke test PASSED — NVIDIA NIM is operational\n")
        sys.exit(0)
    else:
        print("✘  Smoke test FAILED — see details above\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
