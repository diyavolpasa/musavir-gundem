from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

import pystray
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)
CMD_OPEN = 1001
CMD_COPY = 1002
CMD_EXIT = 1003
CMD_SHARE = 1004


class WindowsTray:
    def __init__(
        self,
        *,
        open_panel: Callable[[], None],
        copy_public_url: Callable[[], None],
        exit_application: Callable[[], None],
        toggle_sharing: Callable[[], None] | None = None,
    ) -> None:
        self._open_panel = open_panel
        self._copy_public_url = copy_public_url
        self._exit_application = exit_application
        self._toggle_sharing = toggle_sharing
        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32"

    def start(self) -> bool:
        if not self.supported():
            return False
        try:
            self._icon = pystray.Icon(
                "musavir-gundem",
                _create_icon_image(),
                "Müşavir Gündem · Çalışıyor",
                menu=pystray.Menu(
                    pystray.MenuItem(
                        "Dış paylaşımı aç / kapat",
                        lambda _icon, _item: self.handle_command(CMD_SHARE),
                        visible=self._toggle_sharing is not None,
                    ),
                    pystray.MenuItem(
                        "Paneli aç",
                        lambda _icon, _item: self.handle_command(CMD_OPEN),
                        default=True,
                    ),
                    pystray.MenuItem(
                        "Dış adresi kopyala",
                        lambda _icon, _item: self.handle_command(CMD_COPY),
                    ),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem(
                        "Tamamen çık",
                        lambda _icon, _item: self.handle_command(CMD_EXIT),
                    ),
                ),
            )
            self._thread = threading.Thread(
                target=self._icon.run,
                kwargs={"setup": self._mark_ready},
                name="windows-tray",
                daemon=True,
            )
            self._thread.start()
            return self._ready.wait(timeout=5)
        except Exception:
            self._icon = None
            logger.exception("Sistem tepsisi simgesi başlatılamadı")
            return False

    def close(self) -> None:
        if self._icon is not None:
            self._icon.stop()
            self._icon = None
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)
            self._thread = None

    def notify(self, message: str) -> None:
        if self._icon is not None:
            try:
                self._icon.notify(message, "Mali Gündem")
            except Exception:
                logger.warning("Masaüstü bildirimi gösterilemedi", exc_info=True)

    def handle_command(self, command: int) -> None:
        if command == CMD_OPEN:
            self._open_panel()
        elif command == CMD_COPY:
            self._copy_public_url()
        elif command == CMD_EXIT:
            self._exit_application()
        elif command == CMD_SHARE and self._toggle_sharing is not None:
            self._toggle_sharing()

    def _mark_ready(self, icon: pystray.Icon) -> None:
        icon.visible = True
        self._ready.set()


def _create_icon_image() -> Image.Image:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((3, 3, 61, 61), radius=14, fill=(20, 73, 56, 255))
    draw.line((18, 45, 18, 19, 32, 38, 46, 19, 46, 45), fill="white", width=7)
    return image
