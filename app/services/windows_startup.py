from __future__ import annotations

import sys
from pathlib import Path

APP_RUN_NAME = "MusavirGundem"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def application_executable() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    return executable if executable.is_file() else None


def build_startup_command(executable: Path) -> str:
    escaped_path = str(executable).replace("'", "''")
    command = (
        f"Start-Process -FilePath '{escaped_path}' "
        "-ArgumentList '--background' -WindowStyle Hidden"
    )
    return (
        f'powershell.exe -NoProfile -WindowStyle Hidden -Command "{command}"'
    )


def startup_status() -> tuple[bool, bool]:
    executable = application_executable()
    if executable is None or sys.platform != "win32":
        return False, False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, APP_RUN_NAME)
    except FileNotFoundError:
        return True, False
    return True, str(value) == build_startup_command(executable)


def set_startup_enabled(enabled: bool) -> None:
    executable = application_executable()
    if executable is None or sys.platform != "win32":
        raise RuntimeError("Otomatik başlatma yalnızca kurulu Windows uygulamasında kullanılabilir")
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(
                key,
                APP_RUN_NAME,
                0,
                winreg.REG_SZ,
                build_startup_command(executable),
            )
        else:
            try:
                winreg.DeleteValue(key, APP_RUN_NAME)
            except FileNotFoundError:
                pass
