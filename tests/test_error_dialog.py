import ctypes
import sys
from types import SimpleNamespace

import pytest

from app.services.error_dialog import DETAILS_ID, show_error_dialog


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows diagnostic dialog")
def test_native_dialog_renders_long_unicode_error_without_webview_or_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Create real controls, inspect their text and close before the dialog is shown."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    observed: list[str] = []
    details = "PermissionError: erişim yok\n" + "Tanılama satırı ğüşiöç\n" * 2000

    def dialog(instance, template, parent, callback, parameter):
        @type(callback)
        def inspect(window, message, wparam, lparam):
            result = callback(window, message, wparam, lparam)
            if message == 0x0110:
                try:
                    text = ctypes.create_unicode_buffer(len(details) * 2)
                    user.SendDlgItemMessageW(
                        window, DETAILS_ID, 0x000D, len(text), ctypes.addressof(text),
                    )
                    observed.append(text.value)
                finally:
                    callback(window, 0x0111, 1, 0)
            return result

        return user.DialogBoxIndirectParamW(instance, template, parent, inspect, parameter)

    proxy = SimpleNamespace(
        DialogBoxIndirectParamW=dialog, SetDlgItemTextW=user.SetDlgItemTextW,
        SendDlgItemMessageW=user.SendDlgItemMessageW, EndDialog=user.EndDialog,
    )
    monkeypatch.setattr("app.services.error_dialog.ctypes.WinDLL", lambda *a, **kw: proxy)
    show_error_dialog("Tanılama testi", details)
    assert observed == [details.replace("\n", "\r\n")]
