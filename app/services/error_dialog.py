"""A scrollable Windows error dialog, independent of the web server and WebView2."""

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes

DETAILS_ID = 100
COPY_ID = 101


def _dialog_template(title: str) -> bytes:
    def text(value: str) -> bytes:
        return (value + "\0").encode("utf-16-le")

    # Standard DLGTEMPLATE / DLGITEMTEMPLATE, with DWORD-aligned controls.
    data = bytearray(struct.pack("<LLHhhhh", 0x80C808C0, 0, 4, 0, 0, 460, 270))
    data.extend(b"\0\0\0\0" + text(title) + struct.pack("<H", 9) + text("Segoe UI"))
    controls = (
        (0x50000000, 10, 8, 440, 24, 102, 0x82,
         "Hata ayrıntıları aşağıdadır. Kaydırabilir, metni seçip Ctrl+C ile kopyalayabilirsiniz."),
        # Read-only multiline EDIT, vertical scrolling, border and keyboard focus.
        (0x50A10844, 10, 36, 440, 196, DETAILS_ID, 0x81, ""),
        (0x50010000, 10, 242, 110, 18, COPY_ID, 0x80, "Tümünü kopyala"),
        (0x50010001, 360, 242, 90, 18, 1, 0x80, "Kapat"),
    )
    for style, x, y, width, height, identifier, class_id, caption in controls:
        data.extend(b"\0" * (-len(data) % 4))
        data.extend(struct.pack("<LLhhhhH", style, 0, x, y, width, height, identifier))
        data.extend(struct.pack("<HH", 0xFFFF, class_id) + text(caption) + b"\0\0")
    return bytes(data)


def show_error_dialog(title: str, details: str) -> None:
    """Block until closed; use Windows' Unicode EDIT clipboard support."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    )
    user.DialogBoxIndirectParamW.argtypes = [
        wintypes.HINSTANCE, ctypes.c_void_p, wintypes.HWND, callback_type, wintypes.LPARAM,
    ]
    user.DialogBoxIndirectParamW.restype = ctypes.c_ssize_t
    user.SetDlgItemTextW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LPCWSTR]
    user.SendDlgItemMessageW.argtypes = [
        wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ]
    user.SendDlgItemMessageW.restype = ctypes.c_ssize_t
    user.EndDialog.argtypes = [wintypes.HWND, ctypes.c_ssize_t]

    @callback_type
    def on_message(window, message, wparam, lparam):
        if message == 0x0110:  # WM_INITDIALOG
            user.SendDlgItemMessageW(window, DETAILS_ID, 0x00C5, 0x7FFFFFFE, 0)
            user.SetDlgItemTextW(window, DETAILS_ID, details.replace("\n", "\r\n"))
            return 1
        if message == 0x0111:  # WM_COMMAND
            command = wparam & 0xFFFF
            if command == COPY_ID:
                user.SendDlgItemMessageW(window, DETAILS_ID, 0x00B1, 0, -1)  # EM_SETSEL
                user.SendDlgItemMessageW(window, DETAILS_ID, 0x0301, 0, 0)  # WM_COPY
                return 1
            if command in (1, 2):  # Kapat / Escape
                user.EndDialog(window, 1)
                return 1
        if message == 0x0010:  # WM_CLOSE
            user.EndDialog(window, 1)
            return 1
        return 0

    template = ctypes.create_string_buffer(_dialog_template(title))
    if user.DialogBoxIndirectParamW(None, template, None, on_message, 0) == -1:
        raise ctypes.WinError(ctypes.get_last_error())
