from pathlib import Path

from app.services.windows_startup import build_startup_command


def test_startup_command_runs_installed_app_hidden_in_background() -> None:
    command = build_startup_command(Path(r"C:\Program Files\Müşavir Gündem\app.exe"))

    assert command.startswith("powershell.exe -NoProfile -WindowStyle Hidden")
    assert "-ArgumentList '--background'" in command
    assert "-WindowStyle Hidden" in command
    assert "Müşavir Gündem\\app.exe" in command
