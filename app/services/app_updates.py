from __future__ import annotations

import hashlib
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

REPOSITORY = "diyavolpasa/musavir-gundem"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
INSTALLER_NAME = "MusavirGundem-Kurulum.exe"
MAX_INSTALLER_BYTES = 250 * 1024 * 1024


class UpdateError(ValueError):
    """The published update is incomplete or fails verification."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    installer_url: str
    checksum_url: str
    size: int
    digest: str | None = None


@dataclass(frozen=True)
class VerifiedUpdate:
    path: Path
    sha256: str


def version_tuple(version: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"v?\d+\.\d+\.\d+", version):
        raise UpdateError("Yayımlanan sürüm numarası geçersiz")
    return tuple(int(value) for value in version.removeprefix("v").split("."))


def parse_release(payload: object, current_version: str) -> ReleaseInfo | None:
    if not isinstance(payload, dict):
        raise UpdateError("GitHub sürüm yanıtı geçersiz")
    if payload.get("draft") or payload.get("prerelease"):
        return None
    tag = str(payload.get("tag_name", ""))
    if version_tuple(tag) <= version_tuple(current_version):
        return None
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("Yeni sürümün kurulum dosyaları henüz hazır değil")
    by_name = {row.get("name"): row for row in assets if isinstance(row, dict)}
    installer = by_name.get(INSTALLER_NAME, {})
    checksum = by_name.get(f"{INSTALLER_NAME}.sha256", {})
    prefix = f"https://github.com/{REPOSITORY}/releases/download/{tag}/"
    for name, row in ((INSTALLER_NAME, installer), (f"{INSTALLER_NAME}.sha256", checksum)):
        if row.get("state") != "uploaded" or row.get("browser_download_url") != prefix + name:
            raise UpdateError("Yeni sürümün doğrulanmış kurulum bağlantıları henüz hazır değil")
    size = installer.get("size")
    if not isinstance(size, int) or not 0 < size <= MAX_INSTALLER_BYTES:
        raise UpdateError("Kurulum dosyasının boyutu geçersiz")
    digest = installer.get("digest")
    if digest is not None and not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", str(digest)):
        raise UpdateError("GitHub dosya özeti geçersiz")
    return ReleaseInfo(
        tag.removeprefix("v"), prefix + INSTALLER_NAME,
        prefix + f"{INSTALLER_NAME}.sha256", size,
        str(digest)[7:].lower() if digest else None,
    )


class AppUpdateClient:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(30, connect=10), follow_redirects=True,
            headers={
                "User-Agent": "MaliGundem-UpdateCheck", "Accept": "application/vnd.github+json",
            },
        )

    def check(self, current_version: str) -> ReleaseInfo | None:
        client = self._client or self._new_client()
        try:
            with client.stream("GET", LATEST_RELEASE_URL) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > 1024 * 1024:
                        raise UpdateError("GitHub sürüm yanıtı beklenenden büyük")
            import json

            return parse_release(json.loads(content), current_version)
        finally:
            if self._client is None:
                client.close()

    def download(self, release: ReleaseInfo, directory: Path) -> VerifiedUpdate:
        # Revalidate public inputs before accepting an executable download.
        tag = f"v{release.version}"
        version_tuple(tag)
        prefix = f"https://github.com/{REPOSITORY}/releases/download/{tag}/"
        if (release.installer_url != prefix + INSTALLER_NAME
                or release.checksum_url != prefix + INSTALLER_NAME + ".sha256"):
            raise UpdateError("Kurulum adresi bu uygulamanın deposuna ait değil")
        client = self._client or self._new_client()
        temporary: Path | None = None
        try:
            with client.stream("GET", release.checksum_url) as response:
                response.raise_for_status()
                checksum = bytearray()
                for chunk in response.iter_bytes():
                    checksum.extend(chunk)
                    if len(checksum) > 4096:
                        raise UpdateError("SHA256 dosyası geçersiz")
            match = re.fullmatch(rb"\s*([0-9a-fA-F]{64})\s*", checksum)
            if not match:
                raise UpdateError("SHA256 doğrulama değeri okunamadı")
            expected = match.group(1).decode("ascii").lower()
            if release.digest and release.digest != expected:
                raise UpdateError("GitHub ve SHA256 dosyasının doğrulama değerleri uyuşmuyor")
            directory.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix=f"v{release.version}-", dir=directory))
            temporary = folder / (INSTALLER_NAME + ".part")
            digest = hashlib.sha256()
            size = 0
            with client.stream("GET", release.installer_url) as response:
                response.raise_for_status()
                with temporary.open("xb") as output:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > min(release.size, MAX_INSTALLER_BYTES):
                            raise UpdateError("İndirilen kurulum dosyası beklenenden büyük")
                        digest.update(chunk)
                        output.write(chunk)
            if size != release.size or digest.hexdigest() != expected:
                raise UpdateError("Kurulum dosyası doğrulanamadı; güncelleme çalıştırılmadı")
            target = temporary.with_suffix("")
            temporary.replace(target)
            return VerifiedUpdate(target, expected)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if self._client is None:
                client.close()


def verify_download(update: VerifiedUpdate) -> None:
    with update.path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != update.sha256:
            raise UpdateError("Kurulum dosyası indirmeden sonra değişmiş; güncelleme iptal edildi")
