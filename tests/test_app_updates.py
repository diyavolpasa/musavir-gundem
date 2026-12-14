import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.desktop_launcher import DesktopLauncher
from app.services.app_updates import (
    INSTALLER_NAME,
    LATEST_RELEASE_URL,
    REPOSITORY,
    AppUpdateClient,
    UpdateError,
    parse_release,
    verify_download,
)

PAYLOAD = b"test installer bytes"
SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


def release_payload(version: str = "0.17.0") -> dict:
    prefix = f"https://github.com/{REPOSITORY}/releases/download/v{version}/"
    return {
        "tag_name": f"v{version}", "draft": False, "prerelease": False,
        "assets": [
            {"name": INSTALLER_NAME, "state": "uploaded", "size": len(PAYLOAD),
             "digest": f"sha256:{SHA256}", "browser_download_url": prefix + INSTALLER_NAME},
            {"name": INSTALLER_NAME + ".sha256", "state": "uploaded",
             "browser_download_url": prefix + INSTALLER_NAME + ".sha256"},
        ],
    }


def test_version_comparison_stable_releases_and_same_version() -> None:
    assert parse_release(release_payload("0.10.0"), "0.9.0").version == "0.10.0"
    assert parse_release(release_payload("0.16.0"), "0.16.0") is None
    assert parse_release(release_payload("0.15.0"), "0.16.0") is None
    payload = release_payload()
    payload["prerelease"] = True
    assert parse_release(payload, "0.16.0") is None


@pytest.mark.parametrize("change", ["url", "missing", "size", "digest", "version"])
def test_incomplete_or_untrusted_releases_are_rejected(change: str) -> None:
    payload = release_payload()
    if change == "url":
        payload["assets"][0]["browser_download_url"] = "https://example.com/app.exe"
    elif change == "missing":
        payload["assets"].pop()
    elif change == "size":
        payload["assets"][0]["size"] = 10**10
    elif change == "digest":
        payload["assets"][0]["digest"] = "invalid"
    else:
        payload["tag_name"] = "v0.17.0-beta"
    with pytest.raises(UpdateError):
        parse_release(payload, "0.16.0")


def test_check_download_checksum_and_post_download_tampering(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LATEST_RELEASE_URL:
            return httpx.Response(200, json=release_payload())
        if request.url.path.endswith(".sha256"):
            return httpx.Response(200, text=SHA256.upper() + "\n")
        return httpx.Response(200, content=PAYLOAD)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = AppUpdateClient(http)
        release = client.check("0.16.0")
        assert release is not None
        verified = client.download(release, tmp_path)
    assert verified.path.read_bytes() == PAYLOAD
    verify_download(verified)
    verified.path.write_bytes(b"tampered")
    with pytest.raises(UpdateError, match="değişmiş"):
        verify_download(verified)


@pytest.mark.parametrize("kind", ["hash", "truncated", "too_large", "checksum", "digest"])
def test_corrupt_download_never_becomes_executable(tmp_path: Path, kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".sha256"):
            value = "invalid" if kind == "checksum" else ("0" * 64 if kind == "digest" else SHA256)
            return httpx.Response(200, text=value)
        content = PAYLOAD
        if kind == "hash":
            content = b"x" * len(PAYLOAD)
        elif kind == "truncated":
            content = PAYLOAD[:-2]
        elif kind == "too_large":
            content += b"extra"
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(UpdateError):
            AppUpdateClient(http).download(parse_release(release_payload(), "0.16.0"), tmp_path)
    assert not list(tmp_path.rglob("*.exe"))
    assert not list(tmp_path.rglob("*.part"))


def test_update_flow_backs_up_before_handoff_and_stops_only_after_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    launcher = DesktopLauncher()
    launcher.tray = Mock()
    launcher._session_factory = Mock()
    update = SimpleNamespace(path=tmp_path / INSTALLER_NAME)
    client = Mock()
    client.check.return_value = SimpleNamespace(version="0.17.0")
    client.download.return_value = update
    actions: list[str] = []
    monkeypatch.setattr("app.desktop_launcher.AppUpdateClient", lambda: client)
    monkeypatch.setattr("app.desktop_launcher.sys.frozen", True, raising=False)
    monkeypatch.setattr("app.desktop_launcher.ask_question", lambda _: True)
    monkeypatch.setattr(
        "app.desktop_launcher.get_paths", lambda: SimpleNamespace(data_dir=tmp_path),
    )
    monkeypatch.setattr("app.desktop_launcher.create_database_backup", lambda *a, **kw: (
        actions.append("backup") or SimpleNamespace(name="backup.sqlite3")
    ))
    monkeypatch.setattr("app.desktop_launcher.verify_download", lambda _: actions.append("verify"))
    monkeypatch.setattr(
        "app.desktop_launcher.subprocess.Popen", lambda *a, **kw: actions.append("run"),
    )
    launcher._check_updates(manual=True)
    assert actions == ["backup", "verify", "run"]
    assert launcher.stop_event.is_set()


def test_declining_update_does_not_download_or_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = DesktopLauncher()
    client = Mock()
    client.check.return_value = SimpleNamespace(version="0.17.0")
    monkeypatch.setattr("app.desktop_launcher.AppUpdateClient", lambda: client)
    monkeypatch.setattr("app.desktop_launcher.sys.frozen", True, raising=False)
    monkeypatch.setattr("app.desktop_launcher.ask_question", lambda _: False)
    launcher._check_updates(manual=True)
    client.download.assert_not_called()
    assert not launcher.stop_event.is_set()


def test_network_failure_keeps_application_running(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = DesktopLauncher()
    client = Mock()
    client.check.side_effect = httpx.ConnectError("offline")
    monkeypatch.setattr("app.desktop_launcher.AppUpdateClient", lambda: client)
    message = Mock()
    monkeypatch.setattr("app.desktop_launcher.show_message", message)
    launcher._check_updates(manual=True)
    message.assert_called_once()
    assert not launcher.stop_event.is_set()
