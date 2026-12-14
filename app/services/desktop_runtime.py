from __future__ import annotations

import ctypes
import sys
import webbrowser

WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"
RUNTIME_ID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def webview2_available() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(
                    hive, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{RUNTIME_ID}",
                    0, winreg.KEY_READ | view,
                ) as key:
                    version, _ = winreg.QueryValueEx(key, "pv")
                    if str(version) not in {"", "0", "0.0.0.0"}:
                        return True
            except OSError:
                continue
    return False


def show_message(text: str, *, error: bool = False) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Mali Gündem", 0x10 if error else 0x40)


def ask_question(text: str) -> bool:
    return ctypes.windll.user32.MessageBoxW(None, text, "Mali Gündem · Güncelleme", 0x24) == 6


def ensure_webview2() -> bool:
    if webview2_available():
        return True
    answer = ctypes.windll.user32.MessageBoxW(
        None,
        "Masaüstü arayüzü için Microsoft Edge WebView2 Runtime gerekiyor.\n\n"
        "Microsoft'un indirme sayfası açılsın mı? Evergreen Runtime kurulumunu "
        "tamamladıktan sonra uygulamayı yeniden açın.",
        "Mali Gündem · WebView2 gerekli", 0x24,
    )
    if answer == 6:
        webbrowser.open(WEBVIEW2_DOWNLOAD_URL)
    return False
