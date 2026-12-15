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


def startup_report(error: BaseException) -> str:
    """Build a report without depending on a working app-data directory."""
    log_paths: list[str] = []
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            try:
                exists = Path(handler.baseFilename).is_file()
            except OSError:
                exists = False
            log_paths.append(f"{handler.baseFilename} (dosya mevcut: {exists})")
    detail = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    return redact_text(
        f"Mali Gündem başlangıç tanılaması\nSürüm: {__version__}\n"
        f"Zaman: {datetime.now(UTC).isoformat()}\nSistem: {platform.platform()}\n"
        f"Paketli uygulama: {bool(getattr(sys, 'frozen', False))}\n"
        f"Program: {sys.executable}\n"
        f"Özel veri klasörü: {os.environ.get('MUSAVIR_GUNDEM_DATA_DIR') or '(varsayılan)'}\n"
        f"Log dosyaları: {'; '.join(log_paths) or '(log dosyası henüz oluşturulmamış)'}\n\n"
        f"Hata ayrıntısı:\n{detail}"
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


def show_startup_error(error: BaseException) -> None:
    import ctypes

    report = startup_report(error)
    path = save_startup_report(report)
    location = f"Tanılama dosyası:\n{path}" if path else "Tanılama dosyası yazılamadı."
    answer = ctypes.windll.user32.MessageBoxW(
        None,
        f"Uygulama açılamadı:\n\n{error}\n\n{location}\n\n"
        "Hata ayrıntıları panoya kopyalansın mı?\n"
        "Evet'i seçip destek görüşmesine Ctrl+V ile yapıştırabilirsiniz.",
        "Mali Gündem · Başlangıç hatası", 0x14,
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
