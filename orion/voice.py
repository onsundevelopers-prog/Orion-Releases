"""Speech input and output, with honest capability reporting.

Text to speech uses the operating system voice: SAPI on Windows, ``say`` on
macOS, ``espeak-ng`` or ``spd-say`` on Linux. Speech to text uses
``faster-whisper`` when it is installed.

Wake-word listening is only reported as active when a transcription backend is
present *and* the listener has been started. There is no pretend microphone.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

WAKE_RE = re.compile(r"(?i)\b(?:hey\s+)?orion\b[,.!?:\s]*")


def detect_wake_word(text: str, word: str = "orion") -> Optional[str]:
    """Return the command after the wake word, or None if it is absent.

    ``"Hey Orion, open the files"`` -> ``"open the files"``.
    ``"Orion"`` alone -> ``""`` (the user called, but gave no command).
    """
    if not text or not word:
        return None
    pattern = re.compile(rf"(?i)\b(?:hey\s+)?{re.escape(word)}\b[,.!?:\s]*")
    match = pattern.search(text)
    if not match:
        return None
    return text[match.end():].strip()


def _command_exists(name: str) -> Optional[str]:
    return shutil.which(name)


class VoiceEngine:
    """A small, real TTS/STT facade."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._listening = False
        self._last_error: Optional[str] = None
        self._transcriber = None

    # -- capability ----------------------------------------------------
    def tts_backend(self) -> Optional[str]:
        if os.name == "nt":
            powershell = _command_exists("powershell") or _command_exists("pwsh")
            return "sapi" if powershell else None
        if sys.platform == "darwin" and _command_exists("say"):
            return "say"
        for candidate in ("espeak-ng", "espeak", "spd-say"):
            if _command_exists(candidate):
                return candidate
        return None

    def stt_backend(self) -> Optional[str]:
        try:
            import faster_whisper  # type: ignore  # noqa: F401
        except ImportError:
            return None
        return "faster-whisper"

    def status(self) -> Dict[str, Any]:
        tts = self.tts_backend()
        stt = self.stt_backend()
        enabled = bool(self.config.get("voice.wake_word_enabled"))
        return {
            "tts": tts,
            "stt": stt,
            "speaking": self.is_speaking(),
            "wake_word": str(self.config.get("voice.wake_word") or "orion"),
            "wake_word_enabled": enabled,
            "listening": bool(self._listening and stt),
            "wake_word_ready": bool(enabled and stt),
            "voice": str(self.config.get("voice.voice") or ""),
            "rate": int(self.config.get("voice.rate") or 0),
            "last_error": self._last_error,
            "install_hint": None if stt else "pip install faster-whisper (needs a microphone and a model download)",
        }

    # -- speech out -----------------------------------------------------
    def speak(self, text: str) -> Dict[str, Any]:
        message = str(text or "").strip()
        if not message:
            return {"ok": False, "reason": "empty"}
        backend = self.tts_backend()
        if backend is None:
            self._last_error = "no text-to-speech engine is installed"
            return {"ok": False, "reason": self._last_error}
        self.stop()
        try:
            process = self._spawn(message, backend)
        except OSError as exc:
            self._last_error = f"could not start {backend}: {exc}"
            return {"ok": False, "reason": self._last_error}
        with self._lock:
            self._process = process
        return {"ok": True, "backend": backend, "pid": process.pid}

    def _spawn(self, text: str, backend: str) -> subprocess.Popen:
        rate = int(self.config.get("voice.rate") or 0)
        voice = str(self.config.get("voice.voice") or "")
        if backend == "sapi":
            shell = _command_exists("powershell") or _command_exists("pwsh") or "powershell"
            escaped = text.replace("'", "''")
            rate_arg = f"$s.Rate = {max(-10, min(10, rate))};" if rate else ""
            voice_arg = f"$s.SelectVoice('{voice}');" if voice else ""
            script = (
                "Add-Type -AssemblyName System.Speech;"
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                f"{voice_arg}{rate_arg}$s.Speak('{escaped}');"
            )
            return subprocess.Popen([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if backend == "say":
            args = ["say"]
            if rate:
                args += ["-r", str(max(90, 180 + rate * 15))]
            if voice:
                args += ["-v", voice]
            return subprocess.Popen(args + [text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if backend == "spd-say":
            args = ["spd-say"]
            if rate:
                args += ["-r", str(max(-100, min(100, rate * 10)))]
            return subprocess.Popen(args + [text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        args = [backend, "-s", str(max(80, 175 + rate * 12))]
        if voice:
            args += ["-v", voice]
        return subprocess.Popen(args + [text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def is_speaking(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    def stop(self) -> bool:
        with self._lock:
            process = self._process
        if process is None or process.poll() is not None:
            return False
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
        with self._lock:
            self._process = None
        return True

    # -- speech in ------------------------------------------------------
    def transcribe(self, wav_path: str | Path) -> Dict[str, Any]:
        if self.stt_backend() is None:
            return {"ok": False, "reason": "speech recognition is not installed (pip install faster-whisper)"}
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError as exc:
            return {"ok": False, "reason": f"faster-whisper is not importable: {exc}"}
        if self._transcriber is None:
            self._transcriber = WhisperModel(str(self.config.get("voice.stt_model") or "base"), device="cpu", compute_type="int8")
        try:
            segments, info = self._transcriber.transcribe(str(wav_path), vad_filter=True)
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"transcription failed: {exc}"}
        return {"ok": True, "text": text, "language": getattr(info, "language", None)}

    def listen_once(self, seconds: int = 5) -> Dict[str, Any]:
        """Record one clip and transcribe it. Needs sounddevice and a microphone."""
        if self.stt_backend() is None:
            return {"ok": False, "reason": "speech recognition is not installed (pip install faster-whisper)"}
        try:
            import sounddevice  # type: ignore
            import wave  # noqa: F401
        except ImportError:
            return {"ok": False, "reason": "microphone capture needs sounddevice (pip install sounddevice)"}
        try:
            import sounddevice as sd  # type: ignore
        except ImportError as exc:
            return {"ok": False, "reason": str(exc)}
        sample_rate = 16000
        try:
            recording = sd.rec(int(seconds * sample_rate), samplerate=sample_rate, channels=1, dtype="int16")
            sd.wait()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"microphone capture failed: {exc}"}
        import wave as wave_module

        handle, path = tempfile.mkstemp(suffix=".wav")
        os.close(handle)
        try:
            with wave_module.open(path, "wb") as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(sample_rate)
                stream.writeframes(recording.tobytes())
            result = self.transcribe(path)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if not result.get("ok"):
            return result
        command = detect_wake_word(result["text"], str(self.config.get("voice.wake_word") or "orion"))
        return {"ok": True, "text": result["text"], "command": command, "woke": command is not None}

    def set_listening(self, listening: bool) -> Dict[str, Any]:
        if listening and self.stt_backend() is None:
            return {"ok": False, "reason": "speech recognition is not installed"}
        self._listening = bool(listening)
        return {"ok": True, "listening": self._listening}
