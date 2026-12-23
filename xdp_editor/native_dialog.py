"""Narrow Win32 file-dialog adapter. No screenshots, mouse or foreground activation."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes as W
from pathlib import Path


class FileDialog:
    def __init__(self, pid: int):
        if sys.platform != "win32":
            raise RuntimeError("XDPPro integration requires Windows")
        self.pid = pid
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        self.api.EnumWindows.argtypes = [self.callback, W.LPARAM]
        self.api.EnumChildWindows.argtypes = [W.HWND, self.callback, W.LPARAM]
        self.api.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        self.api.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        self.api.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        self.api.IsWindowVisible.argtypes = [W.HWND]
        self.api.IsWindowEnabled.argtypes = [W.HWND]
        self.api.GetDlgCtrlID.argtypes = [W.HWND]
        self.api.GetDlgItem.argtypes = [W.HWND, ctypes.c_int]
        self.api.GetDlgItem.restype = W.HWND
        self.api.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        self.api.SendMessageTimeoutW.argtypes = [
            W.HWND,
            W.UINT,
            W.WPARAM,
            W.LPCWSTR,
            W.UINT,
            W.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self.api.SendMessageTimeoutW.restype = ctypes.c_size_t

    def text(self, hwnd, class_name=False):
        text = ctypes.create_unicode_buffer(1024)
        (self.api.GetClassNameW if class_name else self.api.GetWindowTextW)(hwnd, text, len(text))
        return text.value

    def dialogs(self):
        found = []

        def visit(hwnd, _):
            pid = W.DWORD()
            self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == self.pid and self.api.IsWindowVisible(hwnd) and self.text(hwnd, True) == "#32770":
                found.append(hwnd)
            return True

        self.api.EnumWindows(self.callback(visit), 0)
        return found

    def complete(self, hwnd, path: Path):
        if not self.api.IsWindowEnabled(hwnd):
            raise RuntimeError("File dialog is blocked by another modal")
        edits = []

        def visit(child, _):
            if (
                self.text(child, True) == "Edit"
                and self.api.GetDlgCtrlID(child) in {1001, 1148}
                and self.api.IsWindowVisible(child)
            ):
                edits.append(child)
            return True

        self.api.EnumChildWindows(hwnd, self.callback(visit), 0)
        if len(edits) != 1:
            raise RuntimeError("Cannot uniquely identify file-name control")
        result = ctypes.c_size_t()
        if (
            not self.api.SendMessageTimeoutW(edits[0], 12, 0, str(path), 2, 2000, ctypes.byref(result))
            or not result.value
        ):
            raise RuntimeError("File name was not accepted")
        button = self.api.GetDlgItem(hwnd, 1)
        if not button or not self.api.PostMessageW(button, 245, 0, 0):
            raise RuntimeError("Cannot submit file dialog")


def file_command(ide, command: str, path: str) -> dict:
    """Drive only Open/Save As dialogs owned by the already attached XDPPro process."""
    if command not in {"打开工程", "工程另存为"}:
        raise ValueError("Unsupported file command")
    destination = Path(path).resolve()
    if destination.suffix.lower() != ".xdp":
        raise ValueError("Expected .xdp project")
    if command == "工程另存为" and destination.exists():
        raise FileExistsError("Snapshot output must be a new file")
    if command == "打开工程" and not destination.is_file():
        raise FileNotFoundError(destination)
    if not ide.status()["attached"]:
        ide.attach()
    # Only the owner thread speaks to the persistent helper. A native-dialog
    # observer runs alongside it without using the helper or the IDE lock.
    with ide._lock:
        dialogs = FileDialog(ide._target["pid"])
        if dialogs.dialogs():
            raise RuntimeError("XDPPro has an existing modal dialog; resolve it before another operation")
        finished = threading.Event()
        stop_observer = threading.Event()
        failures = []

        def observe():
            try:
                deadline = time.monotonic() + 15
                selected = None
                while time.monotonic() < deadline and not stop_observer.is_set():
                    candidates = dialogs.dialogs()
                    if len(candidates) > 1:
                        raise RuntimeError("Multiple dialogs appeared; outcome unknown")
                    if len(candidates) == 1:
                        selected = candidates[0]
                        title = dialogs.text(selected)
                        expected_titles = (
                            {"另存为", "Save As"}
                            if command == "工程另存为"
                            else {"打开PLC工程文件", "打开", "Open"}
                        )
                        if title not in expected_titles:
                            raise RuntimeError(f"Unexpected confirmation/error dialog: {title}")
                        # Win32 reports a dialog before its child controls finish initializing.
                        time.sleep(0.15)
                        if command == "工程另存为" and destination.exists():
                            raise FileExistsError("Snapshot path appeared before save; refusing overwrite")
                        dialogs.complete(selected, destination)
                        break
                    time.sleep(0.05)
                if selected is None:
                    raise RuntimeError("File dialog did not appear; do not blindly retry")
                while time.monotonic() < deadline:
                    candidates = dialogs.dialogs()
                    if not candidates:
                        if command == "工程另存为" and not destination.is_file():
                            time.sleep(0.05)
                            continue
                        return
                    if candidates != [selected]:
                        raise RuntimeError(
                            "Confirmation or error dialog appeared; no automatic confirmation sent"
                        )
                    time.sleep(0.05)
                raise RuntimeError("File operation did not complete; outcome unknown")
            except Exception as exc:
                failures.append(exc)
            finally:
                finished.set()

        observer = threading.Thread(target=observe, daemon=True)
        observer.start()
        try:
            ide._run("invoke_menu", name=command)
            if not finished.wait(timeout=16):
                raise RuntimeError("File operation still pending; do not blindly retry")
            if failures:
                raise failures[0]
            return {"ok": True, "command": command, "path": str(destination), "screenshots": False}
        finally:
            stop_observer.set()
            observer.join(timeout=2)
