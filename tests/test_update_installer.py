import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

_spec = importlib.util.spec_from_file_location(
    "installer_app", Path(__file__).resolve().parents[1] / "packaging" / "installer_app.py",
)
installer_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installer_app)


def test_install_replaces_executable_without_touching_user_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    target = tmp_path / "Programs" / "MusavirGundem"
    target.mkdir(parents=True)
    (target / installer_app.APP_EXE).write_bytes(b"old-app")
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / installer_app.APP_EXE).write_bytes(b"new-app")
    (payload / "THIRD_PARTY_NOTICES.txt").write_text("notices", encoding="utf-8")
    data = tmp_path / "userdata.sqlite3"
    data.write_bytes(b"existing-user-data")
    setup = tmp_path / "setup.exe"
    setup.write_bytes(b"installer")
    monkeypatch.setattr(installer_app, "install_dir", lambda: target)
    monkeypatch.setattr(installer_app, "bundle_path", lambda path: payload / Path(path).name)
    monkeypatch.setattr(installer_app.sys, "executable", str(setup))
    monkeypatch.setattr(installer_app, "create_shortcut", Mock())
    monkeypatch.setattr(installer_app, "register_uninstaller", Mock())
    assert installer_app.install(desktop_shortcut=False) == target / installer_app.APP_EXE
    assert (target / installer_app.APP_EXE).read_bytes() == b"new-app"
    assert data.read_bytes() == b"existing-user-data"
    assert not list(target.glob("*.new"))


def test_update_waits_for_old_app_before_install_and_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(installer_app, "wait_for_application", lambda pid: calls.append(pid))
    monkeypatch.setattr(installer_app, "ensure_webview2", lambda: True)
    monkeypatch.setattr(
        installer_app, "install", lambda **kw: calls.append("install") or Path("app.exe"),
    )
    monkeypatch.setattr(installer_app.subprocess, "Popen", lambda *a, **kw: calls.append("launch"))
    assert installer_app.update_install(4321) == 0
    assert calls == [4321, "install", "launch"]


def test_wait_failure_does_not_install_or_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        installer_app, "wait_for_application", Mock(side_effect=RuntimeError("busy")),
    )
    install = Mock()
    monkeypatch.setattr(installer_app, "install", install)
    message = Mock()
    monkeypatch.setattr(installer_app, "show_startup_error", message)
    assert installer_app.update_install(4321) == 1
    install.assert_not_called()
    message.assert_called_once()


@pytest.mark.parametrize("stage", ["install_dir", "ensure_webview2", "install", "Popen"])
def test_interactive_setup_reports_errors_including_launch_failure(
    monkeypatch: pytest.MonkeyPatch, stage: str,
) -> None:
    monkeypatch.setattr(installer_app, "message", Mock(return_value=installer_app.IDYES))
    monkeypatch.setattr(installer_app, "install_dir", lambda: Path("install-dir"))
    monkeypatch.setattr(installer_app, "ensure_webview2", lambda: True)
    monkeypatch.setattr(installer_app, "install", lambda **kw: Path("app.exe"))
    monkeypatch.setattr(installer_app.subprocess, "Popen", Mock())
    error = PermissionError("kurulum dosyasına erişilemiyor")
    target = installer_app.subprocess if stage == "Popen" else installer_app
    monkeypatch.setattr(target, stage, Mock(side_effect=error))
    show = Mock()
    monkeypatch.setattr(installer_app, "show_startup_error", show)
    assert installer_app.interactive_install() == 1
    show.assert_called_once_with(error, context="Kurulum hatası")
