from __future__ import annotations

import ctypes
from ctypes import wintypes


class DesktopInstance:
    """One desktop UI per Windows session; a second launch reveals the first."""

    def __init__(self, name: str = "MaliGundem") -> None:
        self._name = name
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel.CreateMutexW.restype = wintypes.HANDLE
        self._kernel.CreateEventW.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR,
        ]
        self._kernel.CreateEventW.restype = wintypes.HANDLE
        self._kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._mutex = None
        self._show = None

    def acquire(self) -> bool:
        # Create the event first so even a second launch during startup can
        # signal the owner before its GUI loop becomes ready.
        self._show = self._kernel.CreateEventW(None, False, False, f"Local\\{self._name}Show")
        self._mutex = self._kernel.CreateMutexW(None, False, f"Local\\{self._name}Desktop")
        if not self._show or not self._mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        existing = ctypes.get_last_error() == 183
        if existing:
            self._kernel.SetEvent(self._show)
        return not existing

    def show_requested(self) -> bool:
        return bool(self._show) and self._kernel.WaitForSingleObject(self._show, 0) == 0

    def close(self) -> None:
        for handle in (self._mutex, self._show):
            if handle:
                self._kernel.CloseHandle(handle)
        self._mutex = self._show = None
