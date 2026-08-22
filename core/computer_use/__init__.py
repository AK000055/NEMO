"""
core/computer_use/__init__.py
================================
NEMO Phase 18 -- Universal Desktop Agent: Computer Use Layer

Public API for the generic computer interaction layer.

This package provides NEMO with the ability to interact with any
desktop application, even ones it has never seen before.

Quick start
-----------
    from core.computer_use import ComputerController

    cc = ComputerController()
    obs = cc.observe()
    print(obs.active_title)
    cc.click_text("New Document")
    cc.verify({"strategy": "window_visible", "title": "Untitled"})
"""

from core.computer_use.controller import ComputerController
from core.computer_use.input import InputController, InputResult
from core.computer_use.observation import ScreenObservation, ScreenObserver
from core.computer_use.recovery import RecoveryEngine, RecoveryResult, RecoveryStrategy
from core.computer_use.screen import ScreenCapture, ScreenResult
from core.computer_use.verification import ComputerVerifier, VerificationResult
from core.computer_use.vision import UIElement, VisionController, VisionResult
from core.computer_use.window import WindowInfo, WindowManager, WindowResult

__all__ = [
    "ComputerController",
    "ScreenCapture", "ScreenResult",
    "InputController", "InputResult",
    "WindowManager", "WindowResult", "WindowInfo",
    "ScreenObserver", "ScreenObservation",
    "VisionController", "VisionResult", "UIElement",
    "ComputerVerifier", "VerificationResult",
    "RecoveryEngine", "RecoveryResult", "RecoveryStrategy",
]
