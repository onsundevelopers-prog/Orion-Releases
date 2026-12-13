"""Windows screen and input control.

Real Win32 calls through ``ctypes``: screenshot, window list, focus, click and
text entry. Every method refuses to run unless ``computer.allow`` is true, and
the tool layer asks the user for approval before each action.

On a non-Windows machine the driver reports itself unavailable. It does not
pretend to control a screen it cannot see.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

IS_WINDOWS = os.name == "nt"


class ComputerError(RuntimeError):
    pass


class ComputerDriver:
    def __init__(self, config: Any, root: Path) -> None:
        self.config = config
        self.root = Path(root)
        self._user32 = ctypes.windll.user32 if IS_WINDOWS else None  # type: ignore[attr-defined]

    # -- capability ----------------------------------------------------
    def available(self) -> Dict[str, Any]:
        state: Dict[str, Any] = {
            "platform": sys.platform,
            "allowed": bool(self.config.get("computer.allow")),
        }
        if not IS_WINDOWS:
            state.update({
                "available": False,
                "reason": "screen control is implemented for Windows only; this machine is " + sys.platform,
            })
            return state
        if not state["allowed"]:
            state.update({
                "available": False,
                "reason": "computer control is off; set computer.allow to true in settings",
            })
            return state
        try:
            width = self._user32.GetSystemMetrics(0)
            height = self._user32.GetSystemMetrics(1)
        except Exception as exc:  # noqa: BLE001
            state.update({"available": False, "reason": f"Win32 calls failed: {exc}"})
            return state
        state.update({"available": True, "screen": {"width": width, "height": height}})
        return state

    def _require(self) -> None:
        state = self.available()
        if not state.get("available"):
            raise ComputerError(str(state.get("reason") or "computer control is unavailable"))

    # -- screen --------------------------------------------------------
    def screenshot(self, target: Path) -> Path:
        self._require()
        try:
            from PIL import ImageGrab  # type: ignore
        except ImportError as exc:
            raise ComputerError("screenshots need Pillow (pip install pillow)") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        image = ImageGrab.grab(all_screens=True)
        image.save(target)
        return target

    def windows(self) -> List[Dict[str, Any]]:
        self._require()
        results: List[Dict[str, Any]] = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)  # type: ignore[attr-defined]

        def callback(hwnd, _lparam):  # type: ignore[no-untyped-def]
            if not self._user32.IsWindowVisible(hwnd):
                return True
            length = self._user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buffer, length + 1)
            rect = (ctypes.c_long * 4)()
            self._user32.GetWindowRect(hwnd, rect)
            results.append({
                "handle": int(hwnd),
                "title": buffer.value,
                "rect": [rect[0], rect[1], rect[2], rect[3]],
            })
            return True

        self._user32.EnumWindows(EnumWindowsProc(callback), 0)
        return results[:100]

    def focus(self, title: str) -> Dict[str, Any]:
        self._require()
        needle = str(title or "").lower().strip()
        if not needle:
            raise ComputerError("a window title is required")
        for window in self.windows():
            if needle in window["title"].lower():
                handle = window["handle"]
                self._user32.ShowWindow(handle, 9)  # SW_RESTORE
                self._user32.SetForegroundWindow(handle)
                return window
        raise ComputerError(f"no visible window title contains {title!r}")

    # -- input ---------------------------------------------------------
    def click(self, x: int, y: int) -> None:
        self._require()
        self._user32.SetCursorPos(int(x), int(y))
        time.sleep(0.05)
        self._user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
        self._user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP

    def type(self, text: str) -> None:
        self._require()
        from .wininput import send_unicode

        send_unicode(str(text))
