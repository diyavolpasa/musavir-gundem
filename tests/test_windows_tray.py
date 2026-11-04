from app.services.windows_tray import CMD_COPY, CMD_EXIT, CMD_OPEN, WindowsTray


def test_tray_commands_call_only_the_selected_action() -> None:
    actions: list[str] = []
    tray = WindowsTray(
        open_panel=lambda: actions.append("open"),
        copy_public_url=lambda: actions.append("copy"),
        exit_application=lambda: actions.append("exit"),
    )

    tray.handle_command(CMD_OPEN)
    tray.handle_command(CMD_COPY)
    tray.handle_command(CMD_EXIT)

    assert actions == ["open", "copy", "exit"]
