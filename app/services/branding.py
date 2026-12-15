from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path

BRANDING_DIR = Path(__file__).resolve().parents[1] / "web" / "static" / "branding"
APP_ICON = BRANDING_DIR / "mali-gundem.ico"
APP_LOGO = BRANDING_DIR / "mali-gundem.png"
APP_USER_MODEL_ID = "MaliGundem.Desktop"


def set_application_identity() -> None:
    if sys.platform == "win32":
        shell = ctypes.windll.shell32
        shell.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
        shell.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        if shell.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID) < 0:
            logging.getLogger(__name__).warning("Windows görev çubuğu kimliği ayarlanamadı")
