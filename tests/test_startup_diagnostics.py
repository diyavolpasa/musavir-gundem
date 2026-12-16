import logging
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.services.startup_diagnostics import save_startup_report, show_startup_error, startup_report


def test_report_works_without_normal_log_directory() -> None:
    report = startup_report(PermissionError("veri klasörüne erişilemiyor"))
    assert "PermissionError" in report
    assert "veri klasörüne erişilemiyor" in report
    assert "Log dosyaları:" in report


def test_fallback_report_is_saved_in_known_temp_location(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    path = save_startup_report("tanılama ayrıntısı")
    assert path is not None
    assert path.parent == tmp_path
    assert path.read_text(encoding="utf-8") == "tanılama ayrıntısı"


def test_write_failure_still_allows_copying_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.startup_diagnostics.save_startup_report", lambda _: None)
    monkeypatch.setattr(
        "app.services.startup_diagnostics.show_error_dialog", Mock(side_effect=OSError("UI")),
    )
    message = Mock(return_value=6)
    monkeypatch.setattr("ctypes.windll.user32.MessageBoxW", message)
    copy = Mock()
    monkeypatch.setattr("app.services.startup_diagnostics.subprocess.run", copy)
    show_startup_error(RuntimeError("sunucu açılamadı"))
    assert "dosyası yazılamadı" in message.call_args.args[1]
    assert "sunucu açılamadı" in copy.call_args.kwargs["input"]


def test_popup_contains_original_error_chain_even_without_report_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.startup_diagnostics.save_startup_report", lambda _: None)
    dialog = Mock()
    monkeypatch.setattr("app.services.startup_diagnostics.show_error_dialog", dialog)
    try:
        try:
            raise PermissionError(10013, "socket access denied")
        except PermissionError as exc:
            raise RuntimeError("Yerel uygulama başlatılamadı") from exc
    except RuntimeError as exc:
        show_startup_error(exc)
    text = dialog.call_args.args[1]
    assert "PermissionError" in text
    assert "10013" in text
    assert "socket access denied" in text
    assert "RuntimeError" in text
    assert "dosyası yazılamadı" in text


def test_popup_includes_redacted_server_log_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    handler = logging.FileHandler(tmp_path / "server.log", encoding="utf-8")
    root = logging.getLogger()
    root.addHandler(handler)
    monkeypatch.setattr("app.services.startup_diagnostics.save_startup_report", lambda _: None)
    dialog = Mock()
    monkeypatch.setattr("app.services.startup_diagnostics.show_error_dialog", dialog)
    try:
        root.error("bind failed: WinError 10013 password=private-value")
        show_startup_error(SystemExit(1))
        text = dialog.call_args.args[1]
        assert "bind failed: WinError 10013" in text
        assert "private-value" not in text
    finally:
        root.removeHandler(handler)
        handler.close()


def test_report_identifies_actual_log_file(tmp_path: Path) -> None:
    path = tmp_path / "actual.jsonl"
    handler = logging.FileHandler(path, encoding="utf-8")
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        report = startup_report(RuntimeError("test"))
        assert str(path) in report
        assert "dosya mevcut: True" in report
    finally:
        root.removeHandler(handler)
        handler.close()
