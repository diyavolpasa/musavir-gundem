from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from app.desktop_launcher import DesktopLauncher
from app.services.desktop_instance import DesktopInstance


def test_window_closes_to_tray_but_explicit_exit_really_closes() -> None:
    launcher = DesktopLauncher()
    launcher.window = Mock()
    launcher._tray_ready = True
    assert launcher._on_closing() is False
    launcher.window.hide.assert_called_once()
    assert not launcher.stop_event.is_set()
    launcher.stop_event.set()
    assert launcher._on_closing() is True


def test_without_tray_window_close_does_not_leave_invisible_process() -> None:
    launcher = DesktopLauncher()
    assert launcher._on_closing() is True
    assert launcher.stop_event.is_set()


def test_share_requires_setup_and_does_not_start_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = DesktopLauncher()
    launcher.window = Mock()
    launcher.tray = Mock()
    launcher._session_factory = Mock()
    monkeypatch.setattr(launcher, "_has_user", lambda _: False)
    start = Mock()
    monkeypatch.setattr(launcher, "_start_tunnel", start)
    launcher._toggle_sharing()
    start.assert_not_called()
    launcher.window.show.assert_called_once()
    launcher.tray.notify.assert_called_once()


def test_duplicate_launch_signals_owner_and_closes_handles() -> None:
    name = f"MaliGundemTest{uuid4().hex}"
    owner = DesktopInstance(name)
    second = DesktopInstance(name)
    try:
        assert owner.acquire()
        assert not second.acquire()
        assert owner.show_requested()
        assert not owner.show_requested()
    finally:
        second.close()
        owner.close()


def test_gui_uses_local_window_persistent_profile_and_no_automatic_tunnel(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    import sys

    launcher = DesktopLauncher()
    window = MagicMock()
    webview = SimpleNamespace(settings={}, create_window=Mock(return_value=window), start=Mock())
    instance = Mock()
    instance.acquire.return_value = True
    monkeypatch.setattr("app.desktop_launcher.DesktopInstance", lambda: instance)
    monkeypatch.setattr("app.desktop_launcher.ensure_webview2", lambda: True)
    monkeypatch.setattr("app.desktop_launcher.show_message", Mock())
    monkeypatch.setattr("app.desktop_launcher.get_paths", lambda: SimpleNamespace(
        logs_dir=tmp_path / "logs", data_dir=tmp_path,
    ))
    monkeypatch.setattr(launcher, "_startup", Mock())
    tunnel = Mock()
    monkeypatch.setattr(launcher, "_start_tunnel", tunnel)
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setitem(
        sys.modules, "webview.menu", SimpleNamespace(Menu=Mock(), MenuAction=Mock()),
    )
    assert launcher.run(background=True) == 0
    assert webview.create_window.call_args.args[1] == "http://127.0.0.1:8765"
    assert webview.create_window.call_args.kwargs["hidden"] is True
    assert webview.start.call_args.kwargs["private_mode"] is False
    assert webview.settings["ALLOW_DOWNLOADS"] is True
    tunnel.assert_not_called()
    instance.close.assert_called_once()


def test_old_browser_server_requires_explicit_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = DesktopLauncher()
    monkeypatch.setattr("app.desktop_launcher.url_is_ready", lambda _: True)
    with pytest.raises(RuntimeError, match="eski PowerShell"):
        launcher._startup()
    assert launcher.server is None


def test_server_thread_failure_is_captured_and_health_wait_stops() -> None:
    launcher = DesktopLauncher()
    launcher.server = Mock()
    launcher.server.run.side_effect = OSError(10013, "socket access denied")
    launcher._run_server()
    assert launcher._server_failed.is_set()
    assert "socket access denied" in str(launcher._server_error)
    assert not launcher._wait_for_url("http://127.0.0.1:8765", 30)


def test_loopback_health_check_ignores_system_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.desktop_launcher import url_is_ready

    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.status = 200
    build = Mock(return_value=opener)
    monkeypatch.setattr("app.desktop_launcher.urllib.request.build_opener", build)
    assert url_is_ready("http://127.0.0.1:8765")
    assert build.call_args.args[0].proxies == {}
