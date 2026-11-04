from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_path


@dataclass(frozen=True, slots=True)
class AppPaths:
    data_dir: Path
    database: Path
    logs_dir: Path
    diagnostics_dir: Path
    backups_dir: Path

    def ensure(self) -> AppPaths:
        for directory in (
            self.data_dir,
            self.logs_dir,
            self.diagnostics_dir,
            self.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        return self


def get_paths() -> AppPaths:
    override = os.environ.get("MUSAVIR_GUNDEM_DATA_DIR")
    data_dir = Path(override) if override else user_data_path("MusavirGundem", roaming=False)
    return AppPaths(
        data_dir=data_dir,
        database=data_dir / "musavir_gundem.sqlite3",
        logs_dir=data_dir / "logs",
        diagnostics_dir=data_dir / "diagnostics",
        backups_dir=data_dir / "backups",
    ).ensure()

