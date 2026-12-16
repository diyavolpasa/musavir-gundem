from __future__ import annotations

import logging
import os
import platform
import subprocess
import sys
import tempfile
import traceback
from datetime import UTC, datetime
from pathlib import Path

from app import __version__
from app.security.redaction import redact_text
from app.services.error_dialog import show_error_dialog


def startup_report(error: BaseException) -> str:
    """Build a report without depending on a working app-data directory."""
    log_paths: list[str] = []
    log_tails: list[str] = []
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            try:
                exists = Path(handler.baseFilename).is_file()
            except OSError:
                exists = False
            log_paths.append(f"{handler.baseFilename} (dosya mevcut: {exists})")
            if exists:
                try:
                    with Path(handler.baseFilename).open("rb") as log:
                        log.seek(0, 2)
                        log.seek(max(0, log.tell() - 8192))
                        tail = log.read().decode("utf-8", errors="replace").splitlines()[-20:]
                    log_tails.append(f"{handler.baseFilename}:\n" + "\n".join(tail))
                except OSError:
                    log_tails.append(f"{handler.baseFilename}: Log içeriği okunamadı.")
    detail = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    return redact_text(
        f"Mali Gündem hata tanılaması\nSürüm: {__version__}\n\n"
        f"Hata ayrıntısı:\n{detail}\n"
        f"Zaman: {datetime.now(UTC).isoformat()}\nSistem: {platform.platform()}\n"
        f"Paketli uygulama: {bool(getattr(sys, 'frozen', False))}\n"
        f"Program: {sys.executable}\n"
        f"Özel veri klasörü: {os.environ.get('MUSAVIR_GUNDEM_DATA_DIR') or '(varsayılan)'}\n"
        f"Log dosyaları: {'; '.join(log_paths) or '(log dosyası henüz oluşturulmamış)'}\n\n"
        "Son log kayıtları:\n" + ("\n\n".join(log_tails) or "(okunabilir log kaydı yok)")
    )


def save_startup_report(report: str) -> Path | None:
    """Use the OS temporary folder if normal logging is unavailable."""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="MaliGundem-Baslangic-",
            suffix=".txt", delete=False,
        ) as output:
            output.write(report)
            return Path(output.name)
    except OSError:
        return None


def show_startup_error(error: BaseException, *, context: str = "Başlangıç hatası") -> None:
    import ctypes

    report = startup_report(error)
    path = save_startup_report(report)
    location = f"Tanılama dosyası:\n{path}" if path else "Tanılama dosyası yazılamadı."
    details = f"{context}\n\n{report}\n\n{location}"
    try:
        show_error_dialog(f"Mali Gündem · {context}", details)
        return
    except Exception:
        logging.getLogger(__name__).exception("Ayrıntılı hata penceresi açılamadı")
    # Even when native dialog creation fails, show the report itself, not just a path.
    answer = ctypes.windll.user32.MessageBoxW(
        None,
        f"{details}\n\n"
        "Hata ayrıntıları panoya kopyalansın mı?\n"
        "Evet'i seçip destek görüşmesine Ctrl+V ile yapıştırabilirsiniz.",
        f"Mali Gündem · {context}", 0x14,
    )
    if answer == 6:
        try:
            subprocess.run(
                ["clip.exe"], input=report, text=True, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            ctypes.windll.user32.MessageBoxW(
                None, f"Panoya kopyalanamadı.\n\n{location}", "Mali Gündem", 0x10,
            )
