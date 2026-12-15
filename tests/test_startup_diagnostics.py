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
    message = Mock(return_value=6)
    monkeypatch.setattr("ctypes.windll.user32.MessageBoxW", message)
    copy = Mock()
    monkeypatch.setattr("app.services.startup_diagnostics.subprocess.run", copy)
    show_startup_error(RuntimeError("sunucu açılamadı"))
    assert "dosyası yazılamadı" in message.call_args.args[1]
    assert "sunucu açılamadı" in copy.call_args.kwargs["input"]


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
