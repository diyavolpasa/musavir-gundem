from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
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
from app.services.app_updates import RELEASES_URL, AppUpdateClient, verify_download
from app.services.branding import APP_ICON, set_application_identity
from app.services.desktop_instance import DesktopInstance
from app.services.desktop_runtime import ask_question, ensure_webview2, show_message
from app.services.maintenance import create_database_backup
from app.services.startup_diagnostics import show_startup_error
from app.services.windows_tray import WindowsTray
from app.source_catalog import sync_catalog
from app.web.app import create_app

LOCAL_URL = "http://127.0.0.1:8765"
STARTUP_TIMEOUT_SECONDS = 120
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


def probe_url(url: str, *, timeout: float = 2.0) -> None:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
    ) if url.startswith("http://127.0.0.1:") else urllib.request.build_opener()
    with opener.open(f"{url.rstrip('/')}/healthz", timeout=timeout) as response:
        if response.status != 200:
            raise OSError(f"Sağlık denetimi HTTP {response.status} yanıtı verdi: {url}/healthz")


def url_is_ready(url: str, *, timeout: float = 2.0) -> bool:
    try:
        probe_url(url, timeout=timeout)
        return True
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
        "app_icon": False,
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
        result["app_icon"] = APP_ICON.is_file()
        if not result["app_icon"]:
            errors.append("Uygulama simgesi bulunamadı")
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


def run_startup_test(output_path: Path) -> int:
    """Exercise the packaged HTTP server with a fresh database and a free port."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    data_dir = Path(tempfile.mkdtemp(prefix="startup-test-", dir=output_path.parent))
    previous_data_dir = os.environ.get("MUSAVIR_GUNDEM_DATA_DIR")
    os.environ["MUSAVIR_GUNDEM_DATA_DIR"] = str(data_dir)
    launcher = DesktopLauncher()
    result: dict[str, object] = {"version": __version__, "data_dir": str(data_dir), "ok": False}
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        launcher._startup(port=port, catchup=False)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/setup", timeout=5) as response:
            result["setup_status"] = response.status
            result["ok"] = response.status == 200
    except Exception as exc:
        logger.exception("Paket başlangıç testi başarısız")
        result["error"] = str(exc)
    finally:
        launcher.stop()
        if previous_data_dir is None:
            os.environ.pop("MUSAVIR_GUNDEM_DATA_DIR", None)
        else:
            os.environ["MUSAVIR_GUNDEM_DATA_DIR"] = previous_data_dir
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1


class DesktopLauncher:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.server: uvicorn.Server | None = None
        self.cloudflared: subprocess.Popen[bytes] | None = None
        self.tray: WindowsTray | None = None
        self.window = None
        self.instance: DesktopInstance | None = None
        self.public_url: str | None = None
        self._sharing_lock = threading.Lock()
        self._session_factory: SessionFactory | None = None
        self._tray_ready = False
        self._update_lock = threading.Lock()
        self._server_thread: threading.Thread | None = None
        self._server_failed = threading.Event()
        self._server_error: BaseException | None = None
        self._last_health_error: BaseException | None = None

    def run(self, *, background: bool = False) -> int:
        try:
            paths = get_paths()
            configure_logging(paths.logs_dir, console=False)
            set_application_identity()
            self.instance = DesktopInstance()
            if not self.instance.acquire():
                return 0
            if not ensure_webview2():
                return 1
            self._startup()
            import webview
            from webview.menu import Menu, MenuAction

            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
            self.window = webview.create_window(
                "Mali Gündem · Takip Merkezi", LOCAL_URL,
                width=1320, height=900, min_size=(800, 600), hidden=background,
                text_select=True, zoomable=True, background_color="#f4f7f5",
                menu=[Menu("Uygulama", [
                    MenuAction("Güncellemeleri kontrol et", self.check_updates),
                    MenuAction("Dış paylaşımı aç / kapat", self.toggle_sharing),
                    MenuAction("Dış adresi kopyala", self.copy_public_url),
                    MenuAction("Tamamen çık", self.stop_event.set),
                ])],
            )
            self.window.events.closing += self._on_closing
            self.window.events.closed += self.stop_event.set
            webview.start(
                self._gui_ready, gui="edgechromium", private_mode=False,
                storage_path=str(paths.data_dir / "desktop-profile"),
                icon=str(APP_ICON),
            )
            return 0
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            logger.exception("Masaüstü başlatıcısı sistemi açamadı")
            show_startup_error(exc)
            return 1
        finally:
            self.stop()

    def _startup(self, *, port: int = 8765, catchup: bool = True) -> None:
        local_url = f"http://127.0.0.1:{port}"
        if url_is_ready(local_url):
            raise RuntimeError(
                f"{port} portunda başka bir başlatıcıyla açılmış uygulama çalışıyor. "
                "Önce eski PowerShell/başlatıcı penceresinden onu kapatın, "
                "sonra masaüstü kısayolunu yeniden açın."
            )
        paths = get_paths()
        configure_logging(paths.logs_dir, console=False)
        print(f"Veri klasörü: {paths.data_dir}")
        engine = create_sqlite_engine(paths.database)
        initialize_database(engine)
        session_factory = create_session_factory(engine)
        self._session_factory = session_factory
        sync_catalog(session_factory)

        scheduler = build_scheduler(session_factory)
        app = create_app(session_factory, scheduler=scheduler)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            access_log=False,
        )
        self.server = uvicorn.Server(config)
        self._server_thread = threading.Thread(
            target=self._run_server, name="local-web-server", daemon=True,
        )
        self._server_thread.start()
        if not self._wait_for_url(local_url, STARTUP_TIMEOUT_SECONDS):
            detail = (
                str(self._server_error) or repr(self._server_error)
                if self._server_error else
                f"{STARTUP_TIMEOUT_SECONDS} saniyede yanıt alınamadı. "
                f"Adres: {local_url}/healthz. Son bağlantı hatası: {self._last_health_error}"
            )
            raise RuntimeError(f"Yerel uygulama başlatılamadı: {detail}") from (
                self._server_error or self._last_health_error
            )
        if catchup:
            threading.Thread(
                target=run_startup_catchup,
                args=(session_factory,),
                name="startup-catchup",
                daemon=True,
            ).start()
        print("Yerel uygulama hazır.")

    def _run_server(self) -> None:
        try:
            self.server.run()
        except BaseException as exc:
            self._server_error = exc
            logger.exception("Yerel HTTP sunucusu başlatılamadı")
            self._server_failed.set()
        finally:
            if not self.stop_event.is_set() and not self._server_failed.is_set():
                self._server_error = RuntimeError(
                    "Yerel HTTP sunucusu beklenmedik biçimde durdu. "
                    "Ayrıntılar için aşağıdaki son log kayıtlarına bakın.",
                )
                self._server_failed.set()

    def show_window(self) -> None:
        if self.window is not None:
            self.window.show()
            self.window.restore()

    def _on_closing(self) -> bool:
        if self._tray_ready and not self.stop_event.is_set():
            self.window.hide()
            return False
        self.stop_event.set()
        return True

    def _gui_ready(self) -> None:
        self.tray = WindowsTray(
            open_panel=self.show_window,
            copy_public_url=self.copy_public_url,
            toggle_sharing=self.toggle_sharing,
            exit_application=self.stop_event.set,
        )
        self._tray_ready = self.tray.start()
        if not self._tray_ready:
            logger.warning("Sistem tepsisi kullanılamadı; pencere kapatılınca uygulama çıkacak")
            self.show_window()
        threading.Thread(target=self._auto_updates, name="update-check", daemon=True).start()
        while not self.stop_event.wait(0.3):
            if self.instance is not None and self.instance.show_requested():
                self.show_window()
        self.window.destroy()

    def check_updates(self) -> None:
        threading.Thread(
            target=self._check_updates, kwargs={"manual": True}, name="update-check", daemon=True,
        ).start()

    def _auto_updates(self) -> None:
        if self.stop_event.wait(5):
            return
        while not self.stop_event.is_set():
            self._check_updates(manual=False)
            if self.stop_event.wait(6 * 60 * 60):
                return

    def _check_updates(self, *, manual: bool) -> None:
        if not self._update_lock.acquire(blocking=False):
            return
        try:
            if self.stop_event.is_set():
                return
            client = AppUpdateClient()
            release = client.check(__version__)
            if self.stop_event.is_set():
                return
            if release is None:
                if manual:
                    show_message(f"Uygulamanız güncel. Mevcut sürüm: {__version__}")
                return
            logger.info("Yeni uygulama sürümü bulundu: %s", release.version)
            if self.tray is not None:
                self.tray.notify(f"Yeni sürüm hazır: {release.version}")
            if not getattr(sys, "frozen", False):
                if manual:
                    show_message(
                        f"Yeni sürüm: {release.version}\n\nBu uygulama kaynak koddan çalışıyor. "
                        "Otomatik kurulum, kurulu Windows sürümünde kullanılabilir.\n"
                        + RELEASES_URL,
                    )
                return
            if not ask_question(
                f"Yeni sürüm hazır: {release.version} (mevcut: {__version__}).\n\n"
                "İndirip güncellemek ister misiniz? Verileriniz yedeklenecek; "
                "uygulama kapanıp kurulumdan sonra yeniden açılacak.",
            ) or self.stop_event.is_set():
                return
            if self.tray is not None:
                self.tray.notify("Güncelleme indiriliyor ve doğrulanıyor…")
            update = client.download(release, get_paths().data_dir / "updates")
            if self.stop_event.is_set():
                return
            if self._session_factory is None:
                raise RuntimeError("Veritabanı yedeği hazırlanamadı")
            backup = create_database_backup(self._session_factory, reason="restore-point")
            verify_download(update)
            subprocess.Popen(
                [str(update.path), "--update", "--wait-pid", str(os.getpid())],
                creationflags=CREATE_NO_WINDOW, close_fds=True,
                env={**os.environ, "MUSAVIR_GUNDEM_DATA_DIR": str(get_paths().data_dir)},
            )
            logger.info("Güncelleme kuruluma devredildi; yedek=%s", backup.name)
            self.stop_event.set()
        except Exception as exc:
            logger.exception("Uygulama güncellemesi tamamlanamadı")
            if not self.stop_event.is_set():
                if manual:
                    show_message(
                        f"Güncelleme tamamlanamadı:\n{exc}\n\nUygulama çalışıyor.", error=True,
                    )
                elif self.tray is not None:
                    self.tray.notify("Güncelleme kontrol edilemedi; daha sonra tekrar denenecek.")
        finally:
            self._update_lock.release()

    def toggle_sharing(self) -> None:
        threading.Thread(target=self._toggle_sharing, name="sharing-control", daemon=True).start()

    def _toggle_sharing(self) -> None:
        if not self._sharing_lock.acquire(blocking=False):
            return
        try:
            if self.stop_event.is_set():
                return
            if self.cloudflared is not None and self.cloudflared.poll() is None:
                self._stop_tunnel()
                self.tray.notify("Dış paylaşım kapatıldı. Yerel uygulama çalışıyor.")
                return
            if self._session_factory is None or not self._has_user(self._session_factory):
                self.show_window()
                self.tray.notify("Paylaşmadan önce ilk yönetici hesabını oluşturun.")
                return
            self.tray.notify("Dış paylaşım bağlantısı hazırlanıyor…")
            self.public_url = self._start_tunnel(get_paths().data_dir)
            if self.stop_event.is_set():
                self._stop_tunnel()
                return
            self._copy_to_clipboard(self.public_url)
            self.tray.notify("Paylaşım açıldı. Güncel bağlantı panoya kopyalandı.")
        except Exception as exc:
            logger.exception("Dış paylaşım başlatılamadı")
            self._stop_tunnel()
            if not self.stop_event.is_set():
                show_message(
                    f"Dış paylaşım açılamadı:\n{exc}\n\nYerel uygulama çalışıyor.", error=True,
                )
        finally:
            self._sharing_lock.release()

    def copy_public_url(self) -> None:
        if self.public_url and self.cloudflared and self.cloudflared.poll() is None:
            self._copy_to_clipboard(self.public_url)
            self.tray.notify("Dış bağlantı panoya kopyalandı.")
        else:
            self.tray.notify("Önce 'Dış paylaşımı aç / kapat' seçeneğiyle paylaşımı açın.")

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
        if self.stop_event.is_set() or not self._wait_for_url(public_url, 90):
            raise RuntimeError("Dış adres 90 saniye içinde erişilebilir olmadı")
        (data_dir / "guncel-dis-adres.txt").write_text(public_url, encoding="utf-8")
        return public_url

    def _wait_for_url(self, url: str, seconds: int) -> bool:
        deadline = time.monotonic() + seconds
        local = url.startswith("http://127.0.0.1:")
        while time.monotonic() < deadline and not self.stop_event.wait(0.4):
            if local and self._server_failed.is_set():
                return False
            try:
                probe_url(url, timeout=min(2.0, max(0.01, deadline - time.monotonic())))
                return True
            except (OSError, urllib.error.URLError) as exc:
                if local:
                    self._last_health_error = exc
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

    def _stop_tunnel(self) -> None:
        owned_tunnel = self.cloudflared is not None
        if self.cloudflared is not None and self.cloudflared.poll() is None:
            self.cloudflared.terminate()
            try:
                self.cloudflared.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.cloudflared.kill()
        self.cloudflared = None
        self.public_url = None
        if owned_tunnel:
            (get_paths().data_dir / "guncel-dis-adres.txt").unlink(missing_ok=True)

    def stop(self) -> None:
        self.stop_event.set()
        if self.tray is not None:
            self.tray.close()
        self._stop_tunnel()
        if self.server is not None:
            self.server.should_exit = True
        if self._server_thread is not None:
            self._server_thread.join(timeout=15)
        if self.instance is not None:
            self.instance.close()


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        raise SystemExit(run_self_test(Path(sys.argv[2])))
    if len(sys.argv) == 3 and sys.argv[1] == "--startup-test":
        raise SystemExit(run_startup_test(Path(sys.argv[2])))
    raise SystemExit(DesktopLauncher().run(background="--background" in sys.argv))


if __name__ == "__main__":
    main()
