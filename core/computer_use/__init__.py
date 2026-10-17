"""
core/computer_use/__init__.py
================================
NEMO Phase 19 -- Universal Desktop Agent: Computer Use Layer

Public API for the generic computer interaction layer.

New in Phase 19:
  - AccessibilityController: Windows UI Automation discovery
  - BrowserController: Generic browser automation (Playwright-based)
"""

from core.computer_use.controller import ComputerController
from core.computer_use.input import InputController, InputResult, InputManager
from core.computer_use.observation import ScreenObservation, ScreenObserver
from core.computer_use.recovery import RecoveryEngine, RecoveryResult, RecoveryStrategy
from core.computer_use.screen import ScreenCapture, ScreenResult
from core.computer_use.verification import ComputerVerifier, VerificationResult
from core.computer_use.vision import UIElement, VisionController, VisionResult
from core.computer_use.window import WindowInfo, WindowManager, WindowResult
from core.computer_use.accessibility import AccessibilityController, ControlInfo, AccessibilityResult
from core.computer_use.browser import BrowserController, BrowserResult, PageState

__all__ = [
    "ComputerController",
    "ScreenCapture", "ScreenResult",
    "InputController", "InputResult", "InputManager",
    "WindowManager", "WindowResult", "WindowInfo",
    "ScreenObserver", "ScreenObservation",
    "VisionController", "VisionResult", "UIElement",
    "ComputerVerifier", "VerificationResult",
    "RecoveryEngine", "RecoveryResult", "RecoveryStrategy",
    # Phase 19
    "AccessibilityController", "ControlInfo", "AccessibilityResult",
    "BrowserController", "BrowserResult", "PageState",
]
