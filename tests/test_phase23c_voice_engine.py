"""
ORBIT / NEMO — tests/test_phase23c_voice_engine.py
===================================================
Phase 23C: Unit tests verifying GAP-23-008 fix:
- os.system() replaced with secure subprocess.run() in _EdgeTTS_Backend._play_audio
- shell=False argument passing
- Error handling for FileNotFoundError, subprocess.TimeoutExpired, and generic Exception
- Static analysis verifying zero os.system calls in core/voice_engine.py
"""

import ast
import inspect
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from core.voice_engine import _EdgeTTS_Backend


class TestVoiceEngineAudioPlayback:
    """Tests for secure audio playback in _EdgeTTS_Backend."""

    def test_no_os_system_in_voice_engine_source(self):
        """Static audit: ensure os.system is never called in core/voice_engine.py."""
        engine_path = Path(__file__).resolve().parent.parent / "core" / "voice_engine.py"
        source = engine_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                # Check for os.system(...)
                if isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"
                        and node.func.attr == "system"
                    ):
                        pytest.fail(f"Forbidden os.system call found at line {node.lineno}")

    def test_subprocess_run_called_with_shell_false(self):
        """When pygame is unavailable, _play_audio falls back to subprocess.run with shell=False."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch("subprocess.run") as mock_run:
                backend._play_audio(test_path)

                mock_run.assert_called_once()
                args, kwargs = mock_run.call_args
                cmd = args[0]

                assert cmd == ["cmd.exe", "/c", "start", '""', "/WAIT", test_path]
                assert kwargs.get("shell") is False
                assert kwargs.get("timeout") == 15

    def test_subprocess_run_handles_file_not_found(self):
        """FileNotFoundError during subprocess execution does not raise an unhandled exception."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\nonexistent.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch(
                "subprocess.run",
                side_effect=FileNotFoundError("cmd.exe not found"),
            ):
                with patch("core.voice_engine._vlog") as mock_vlog:
                    # Must not raise
                    backend._play_audio(test_path)
                    mock_vlog.assert_called()
                    assert any(
                        "subprocess audio playback failed" in call.args[0]
                        for call in mock_vlog.call_args_list
                    )

    def test_subprocess_run_handles_timeout_expired(self):
        """subprocess.TimeoutExpired during playback does not raise an unhandled exception."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\hang.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch(
                "subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["cmd.exe"], timeout=15),
            ):
                with patch("core.voice_engine._vlog") as mock_vlog:
                    # Must not raise
                    backend._play_audio(test_path)
                    mock_vlog.assert_called()
                    assert any(
                        "subprocess audio playback failed" in call.args[0]
                        for call in mock_vlog.call_args_list
                    )

    def test_subprocess_run_handles_generic_exception(self):
        """Unexpected exceptions during playback do not crash _play_audio."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch(
                "subprocess.run",
                side_effect=RuntimeError("unexpected OS failure"),
            ):
                with patch("core.voice_engine._vlog") as mock_vlog:
                    backend._play_audio(test_path)
                    mock_vlog.assert_called()
                    assert any(
                        "unexpected audio playback error" in call.args[0]
                        for call in mock_vlog.call_args_list
                    )

    def test_pygame_preferred_over_subprocess(self):
        """If pygame is available and functional, subprocess.run is never invoked."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        mock_pygame = MagicMock()
        mock_pygame.mixer.music.get_busy.side_effect = [True, False]

        with patch.dict("sys.modules", {"pygame": mock_pygame}):
            with patch("subprocess.run") as mock_run:
                backend._play_audio(test_path)

                mock_pygame.mixer.init.assert_called_once()
                mock_pygame.mixer.music.load.assert_called_once_with(test_path)
                mock_pygame.mixer.music.play.assert_called_once()
                mock_run.assert_not_called()
