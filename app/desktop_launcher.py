from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import __version__
from app.db.models import User
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.logging_config import configure_logging
from app.paths import get_paths
from app.scheduler_service import build_scheduler, run_startup_catchup
from app.services.windows_tray import WindowsTray
from app.source_catalog import sync_catalog
from app.web.app import create_app

LOCAL_URL = "http://127.0.0.1:8765"
PUBLIC_URL_PATTERN = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SessionFactory = sessionmaker[Session]
logger = logging.getLogger(__name__)


def bundled_path(name: str) -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / name


def find_cloudflared() -> Path | None:
    candidates = (
        bundled_path("cloudflared.exe"),
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft"
        / "WinGet"
        / "Links"
        / "cloudflared.exe",
        Path("C:/Program Files/cloudflared/cloudflared.exe"),
        Path("C:/Program Files (x86)/cloudflared/cloudflared.exe"),
    )
    return next((path for path in candidates if path.is_file()), None)


def url_is_ready(url: str, *, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/healthz", timeout=timeout) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def run_self_test(output_path: Path) -> int:
    """Verify the files that must survive PyInstaller packaging."""
    from app.services.windows_tray import _create_icon_image
    from app.source_catalog import load_catalog

    result: dict[str, object] = {
        "version": __version__,
        "cloudflared": False,
        "catalog_sources": 0,
        "templates": False,
        "static": False,
        "tray": False,
    }
    errors: list[str] = []
    try:
        cloudflared = find_cloudflared()
        result["cloudflared"] = cloudflared is not None
        if cloudflared is None:
            errors.append("cloudflared.exe bulunamadı")
        result["catalog_sources"] = len(load_catalog())
        result["templates"] = bundled_path("app/web/templates/login.html").is_file()
        result["static"] = bundled_path("app/web/static/app.css").is_file()
        result["tray"] = _create_icon_image().size == (64, 64)
        if not result["templates"]:
            errors.append("HTML şablonları bulunamadı")
        if not result["static"]:
            errors.append("Statik dosyalar bulunamadı")
        if not result["tray"]:
            errors.append("Sistem tepsisi bileşeni hazırlanamadı")
    except Exception as exc:
        errors.append(str(exc))
    result["ok"] = not errors
    result["errors"] = errors
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1


class ConsoleLauncher:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.server: uvicorn.Server | None = None
        self.cloudflared: subprocess.Popen[bytes] | None = None
        self.tray: WindowsTray | None = None

    def run(self, *, background: bool = False) -> int:
        if not background:
            print("MALİ GÜNDEM - Takip Merkezi")
            print(f"Sürüm {__version__}\n")
        try:
            public_url = self._startup(open_browser=not background)
            self._start_tray(public_url)
            if background:
                logger.info("Uygulama Windows açılışında arka planda başlatıldı: %s", public_url)
                self.stop_event.wait()
                return 0
            print("\nSistem hazır.")
            print(f"Yerel adres : {LOCAL_URL}")
            print(f"Dış adres   : {public_url}")
            print("\nBu pencere açık kaldığı sürece sistem çalışır.")
            print("Sistemi durdurmak için ENTER tuşuna basın: ", end="", flush=True)
            threading.Thread(target=self._wait_for_enter, name="console-input", daemon=True).start()
            self.stop_event.wait()
            return 0
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            logger.exception("Masaüstü başlatıcısı sistemi açamadı")
            print(f"\nHATA: {exc}")
            input("Kapatmak için ENTER tuşuna basın: ")
            return 1
        finally:
            self.stop()

    def _startup(self, *, open_browser: bool = True) -> str:
        paths = get_paths()
        configure_logging(paths.logs_dir, console=False)
        print(f"Veri klasörü: {paths.data_dir}")
        engine = create_sqlite_engine(paths.database)
        initialize_database(engine)
        session_factory = create_session_factory(engine)
        sync_catalog(session_factory)

        if url_is_ready(LOCAL_URL):
            print("Yerel uygulama zaten çalışıyor; mevcut oturum kullanılacak.")
        else:
            scheduler = build_scheduler(session_factory)
            app = create_app(session_factory, scheduler=scheduler)
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=8765,
                log_config=None,
                access_log=False,
            )
            self.server = uvicorn.Server(config)
            threading.Thread(target=self.server.run, name="local-web-server", daemon=True).start()
            if not self._wait_for_url(LOCAL_URL, 30):
                raise RuntimeError("Yerel uygulama 30 saniye içinde başlatılamadı")
            threading.Thread(
                target=run_startup_catchup,
                args=(session_factory,),
                name="startup-catchup",
                daemon=True,
            ).start()
        print("Yerel uygulama hazır.")

        if not self._has_user(session_factory):
            print("İlk yönetici hesabını yerel tarayıcı ekranından oluşturun.")
            print("Hesap oluşturulmadan dış bağlantı açılmayacaktır.")
            if open_browser:
                webbrowser.open(f"{LOCAL_URL}/setup")
            while not self.stop_event.wait(1):
                if self._has_user(session_factory):
                    break

        public_url = self._start_tunnel(paths.data_dir)
        self._copy_to_clipboard(public_url)
        if open_browser:
            webbrowser.open(public_url)
        return public_url

    def _start_tunnel(self, data_dir: Path) -> str:
        executable = find_cloudflared()
        if executable is None:
            raise RuntimeError("Paket içindeki Cloudflare bileşeni bulunamadı")
        log_dir = data_dir / "launcher-logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"cloudflared-{time.strftime('%Y%m%d-%H%M%S')}.log"
        print("Güvenli dış bağlantı oluşturuluyor…")
        self.cloudflared = subprocess.Popen(
            [
                str(executable),
                "tunnel",
                "--no-autoupdate",
                "--logfile",
                str(log_path),
                "--url",
                LOCAL_URL,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = time.monotonic() + 75
        public_url = None
        while time.monotonic() < deadline and not self.stop_event.wait(0.5):
            if self.cloudflared.poll() is not None:
                raise RuntimeError("Cloudflare tüneli bağlantı kuramadan kapandı")
            if log_path.exists():
                match = PUBLIC_URL_PATTERN.search(
                    log_path.read_text(encoding="utf-8", errors="replace")
                )
                if match:
                    public_url = match.group(0)
                    break
        if not public_url:
            raise RuntimeError("Cloudflare 75 saniye içinde dış adres üretemedi")
        if not self._wait_for_url(public_url, 90):
            raise RuntimeError("Dış adres 90 saniye içinde erişilebilir olmadı")
        (data_dir / "guncel-dis-adres.txt").write_text(public_url, encoding="utf-8")
        return public_url

    def _wait_for_url(self, url: str, seconds: int) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not self.stop_event.wait(0.4):
            if url_is_ready(url, timeout=2):
                return True
        return False

    @staticmethod
    def _has_user(session_factory: SessionFactory) -> bool:
        with session_factory() as session:
            return session.scalar(select(User.id).limit(1)) is not None

    @staticmethod
    def _copy_to_clipboard(value: str) -> None:
        subprocess.run(
            ["clip.exe"],
            input=value,
            text=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )

    def _start_tray(self, public_url: str) -> None:
        self.tray = WindowsTray(
            open_panel=lambda: webbrowser.open(LOCAL_URL),
            copy_public_url=lambda: self._copy_to_clipboard(public_url),
            exit_application=self.stop_event.set,
        )
        if not self.tray.start():
            logger.warning("Sistem tepsisi kullanılamadı; uygulama çalışmaya devam ediyor")

    def _wait_for_enter(self) -> None:
        try:
            input()
        except (EOFError, OSError):
            return
        self.stop_event.set()

    def stop(self) -> None:
        self.stop_event.set()
        if self.tray is not None:
            self.tray.close()
        if self.cloudflared is not None and self.cloudflared.poll() is None:
            self.cloudflared.terminate()
            try:
                self.cloudflared.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.cloudflared.kill()
        if self.server is not None:
            self.server.should_exit = True


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        raise SystemExit(run_self_test(Path(sys.argv[2])))
    raise SystemExit(ConsoleLauncher().run(background="--background" in sys.argv))


if __name__ == "__main__":
    main()
