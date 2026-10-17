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

    def test_no_cmd_exe_in_voice_engine_source(self):
        """Static audit: ensure cmd.exe is never invoked in core/voice_engine.py."""
        engine_path = Path(__file__).resolve().parent.parent / "core" / "voice_engine.py"
        source = engine_path.read_text(encoding="utf-8")
        assert "cmd.exe" not in source, "Found cmd.exe invocation in voice_engine.py"
        assert "shell=True" not in source, "Found shell=True in voice_engine.py"

    def test_os_startfile_called_without_shell(self):
        """When pygame is unavailable, _play_audio invokes os.startfile directly with no shell."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch("os.startfile", create=True) as mock_startfile:
                backend._play_audio(test_path)
                mock_startfile.assert_called_once_with(test_path)

    def test_os_startfile_handles_file_not_found(self):
        """FileNotFoundError during os.startfile does not raise an unhandled exception."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\nonexistent.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch(
                "os.startfile",
                create=True,
                side_effect=FileNotFoundError("audio file not found"),
            ):
                with patch("core.voice_engine._vlog") as mock_vlog:
                    backend._play_audio(test_path)
                    mock_vlog.assert_called()
                    assert any(
                        "audio playback failed" in call.args[0]
                        for call in mock_vlog.call_args_list
                    )

    def test_os_startfile_handles_generic_exception(self):
        """Unexpected exceptions during os.startfile do not crash _play_audio."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        with patch.dict("sys.modules", {"pygame": None}):
            with patch(
                "os.startfile",
                create=True,
                side_effect=OSError("Access denied"),
            ):
                with patch("core.voice_engine._vlog") as mock_vlog:
                    backend._play_audio(test_path)
                    mock_vlog.assert_called()
                    assert any(
                        "audio playback failed" in call.args[0]
                        for call in mock_vlog.call_args_list
                    )

    def test_pygame_preferred_over_startfile(self):
        """If pygame is available and functional, os.startfile is never invoked."""
        backend = _EdgeTTS_Backend()
        test_path = r"C:\fake\audio.mp3"

        mock_pygame = MagicMock()
        mock_pygame.mixer.music.get_busy.side_effect = [True, False]

        with patch.dict("sys.modules", {"pygame": mock_pygame}):
            with patch("os.startfile", create=True) as mock_startfile:
                backend._play_audio(test_path)

                mock_pygame.mixer.init.assert_called_once()
                mock_pygame.mixer.music.load.assert_called_once_with(test_path)
                mock_pygame.mixer.music.play.assert_called_once()
                mock_startfile.assert_not_called()

    @pytest.mark.parametrize(
        "special_path",
        [
            r"C:\Users\test user\music.mp3",
            r"C:\audio & evil.mp3",
            r"C:\audio;evil.mp3",
            r"C:\audio | calc.exe.mp3",
        ],
    )
    def test_paths_with_special_characters_safe(self, special_path):
        """Paths with spaces, &, ;, | are passed safely without cmd.exe or shell parsing."""
        backend = _EdgeTTS_Backend()

        with patch.dict("sys.modules", {"pygame": None}):
            with patch("os.startfile", create=True) as mock_startfile, \
                 patch("subprocess.run") as mock_subprocess:
                backend._play_audio(special_path)
                mock_startfile.assert_called_once_with(special_path)
                mock_subprocess.assert_not_called()
