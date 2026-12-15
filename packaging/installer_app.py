from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

from app.services.desktop_runtime import ensure_webview2

APP_NAME = "Müşavir Gündem"
APP_FOLDER = "MusavirGundem"
APP_EXE = "MusavirGundem.exe"
UNINSTALL_EXE = "MusavirGundem-Kaldir.exe"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_FOLDER}"
MB_OK = 0x00000000
MB_YESNO = 0x00000004
MB_ICONERROR = 0x00000010
MB_ICONINFORMATION = 0x00000040
MB_ICONQUESTION = 0x00000020
IDYES = 6


def message(text: str, *, flags: int = MB_OK) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, flags)


def bundle_path(relative: str) -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root / relative


def install_dir() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / APP_FOLDER


def start_menu_dir() -> Path:
    return (
        Path(os.environ["APPDATA"])
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
    )


def desktop_dir() -> Path:
    return Path(os.environ.get("USERPROFILE", Path.home())) / "Desktop"


def _ps_quote(value: Path | str) -> str:
    return str(value).replace("'", "''")


def create_shortcut(path: Path, target: Path, *, arguments: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped_arguments = arguments.replace("'", "''")
    script = (
        "$w=New-Object -ComObject WScript.Shell;"
        f"$s=$w.CreateShortcut('{_ps_quote(path)}');"
        f"$s.TargetPath='{_ps_quote(target)}';"
        f"$s.WorkingDirectory='{_ps_quote(target.parent)}';"
        f"$s.IconLocation='{_ps_quote(target)},0';"
        f"$s.Arguments='{escaped_arguments}';"
        "$s.Save()"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(f"Kısayol oluşturulamadı: {result.stderr.strip()}")


def register_uninstaller(target: Path) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "0.16.1")
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "Gündem Takip Merkezi")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(target))
        winreg.SetValueEx(
            key,
            "UninstallString",
            0,
            winreg.REG_SZ,
            f'"{target / UNINSTALL_EXE}" --uninstall',
        )
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def install(*, desktop_shortcut: bool) -> Path:
    target = install_dir().resolve()
    target.mkdir(parents=True, exist_ok=True)
    source_app = bundle_path(f"payload/{APP_EXE}")
    source_notices = bundle_path("payload/THIRD_PARTY_NOTICES.txt")
    if not source_app.is_file():
        raise RuntimeError("Kurulum paketindeki uygulama dosyası bulunamadı")
    # Copy beside the executable, then replace atomically. If the old process
    # still owns the file, leave it intact and retry (onefile bootloader exit).
    staged = target / (APP_EXE + ".new")
    shutil.copy2(source_app, staged)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                staged.replace(target / APP_EXE)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "Uygulama hâlâ açık. Kapatıp kurulumu tekrar çalıştırın.",
                    ) from None
                time.sleep(0.5)
    finally:
        staged.unlink(missing_ok=True)
    shutil.copy2(source_notices, target / "THIRD_PARTY_NOTICES.txt")
    shutil.copy2(Path(sys.executable), target / UNINSTALL_EXE)
    create_shortcut(start_menu_dir() / f"{APP_NAME}.lnk", target / APP_EXE)
    create_shortcut(
        start_menu_dir() / f"{APP_NAME} Kaldır.lnk",
        target / UNINSTALL_EXE,
        arguments="--uninstall",
    )
    if desktop_shortcut:
        create_shortcut(desktop_dir() / f"{APP_NAME}.lnk", target / APP_EXE)
    register_uninstaller(target)
    return target / APP_EXE


def _validated_install_dir() -> Path:
    target = install_dir().resolve()
    expected_parent = (Path(os.environ["LOCALAPPDATA"]) / "Programs").resolve()
    if target.parent != expected_parent or target.name != APP_FOLDER:
        raise RuntimeError("Güvenlik denetimi: beklenmeyen kurulum klasörü")
    return target


def uninstall() -> int:
    answer = message(
        "Uygulama kaldırılsın mı?\n\nToplanan veriler ve ayarlar korunacaktır.",
        flags=MB_YESNO | MB_ICONQUESTION,
    )
    if answer != IDYES:
        return 0
    target = _validated_install_dir()
    for shortcut in (
        start_menu_dir() / f"{APP_NAME}.lnk",
        start_menu_dir() / f"{APP_NAME} Kaldır.lnk",
        desktop_dir() / f"{APP_NAME}.lnk",
    ):
        shortcut.unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except FileNotFoundError:
        pass
    command = f'timeout /t 2 /nobreak >nul & rmdir /s /q "{target}"'
    subprocess.Popen(
        ["cmd.exe", "/d", "/c", command],
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    message("Uygulama kaldırıldı. Kullanıcı verileri korundu.", flags=MB_ICONINFORMATION)
    return 0


def self_test(output: Path) -> int:
    result = {
        "app_payload": bundle_path(f"payload/{APP_EXE}").is_file(),
        "notices": bundle_path("payload/THIRD_PARTY_NOTICES.txt").is_file(),
    }
    result["ok"] = all(result.values())
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1


def interactive_install() -> int:
    intro = (
        "Müşavir Gündem bu bilgisayara kurulacak.\n\n"
        "Python veya başka bir ek program gerekmez.\n"
        f"Kurulum yeri:\n{install_dir()}\n\nDevam edilsin mi?"
    )
    if message(intro, flags=MB_YESNO | MB_ICONQUESTION) != IDYES:
        return 0
    if not ensure_webview2():
        return 1
    desktop_shortcut = (
        message("Masaüstü kısayolu oluşturulsun mu?", flags=MB_YESNO | MB_ICONQUESTION)
        == IDYES
    )
    try:
        executable = install(desktop_shortcut=desktop_shortcut)
    except Exception as exc:
        message(f"Kurulum tamamlanamadı:\n\n{exc}", flags=MB_ICONERROR)
        return 1
    if (
        message(
            "Kurulum tamamlandı. Uygulama şimdi açılsın mı?",
            flags=MB_YESNO | MB_ICONINFORMATION,
        )
        == IDYES
    ):
        subprocess.Popen([str(executable)], close_fds=True)
    return 0


def wait_for_application(process_id: int) -> None:
    if process_id <= 0:
        raise ValueError("Geçersiz uygulama işlem numarası")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, process_id)
    if not handle:
        if ctypes.get_last_error() == 87:  # Already exited.
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 120_000) != 0:
            raise RuntimeError("Uygulama kapanmadı. Kapatıp güncellemeyi tekrar başlatın.")
    finally:
        kernel.CloseHandle(handle)


def update_install(process_id: int) -> int:
    try:
        data_dir = os.environ.get("MUSAVIR_GUNDEM_DATA_DIR")
        if data_dir:
            log_dir = Path(data_dir) / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            logging.basicConfig(
                filename=log_dir / "update-installer.log", encoding="utf-8",
                level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
            )
        logging.info("Güncelleme kurulumu başladı; önceki işlem=%s", process_id)
        wait_for_application(process_id)
        if not ensure_webview2():
            return 1
        executable = install(desktop_shortcut=(desktop_dir() / f"{APP_NAME}.lnk").exists())
        subprocess.Popen([str(executable)], close_fds=True, creationflags=CREATE_NO_WINDOW)
        logging.info("Güncelleme kuruldu ve uygulama yeniden başlatıldı")
        return 0
    except Exception as exc:
        logging.exception("Güncelleme kurulumu başarısız")
        message(
            f"Güncelleme tamamlanamadı:\n\n{exc}\n\nVerileriniz korunuyor. "
            "Kurulum dosyasını tekrar açabilir veya mevcut kısayoldan "
            "uygulamayı başlatabilirsiniz.",
            flags=MB_ICONERROR,
        )
        return 1


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        raise SystemExit(self_test(Path(sys.argv[2])))
    if "--uninstall" in sys.argv:
        raise SystemExit(uninstall())
    if len(sys.argv) == 4 and sys.argv[1:3] == ["--update", "--wait-pid"]:
        raise SystemExit(update_install(int(sys.argv[3])))
    raise SystemExit(interactive_install())


if __name__ == "__main__":
    main()
