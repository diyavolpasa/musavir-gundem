from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.diagnostics import MAX_LOG_BYTES, create_diagnostic_bundle
from app.paths import AppPaths
from app.web.app import create_app


def _factory_and_paths(tmp_path: Path):
    data_dir = tmp_path / "data"
    paths = AppPaths(
        data_dir=data_dir,
        database=data_dir / "musavir.sqlite3",
        logs_dir=data_dir / "logs",
        diagnostics_dir=data_dir / "diagnostics",
        backups_dir=data_dir / "backups",
    ).ensure()
    engine = create_sqlite_engine(paths.database)
    initialize_database(engine)
    return create_session_factory(engine), paths


def test_diagnostic_bundle_masks_secrets_and_excludes_database(tmp_path: Path) -> None:
    factory, paths = _factory_and_paths(tmp_path)
    with factory.begin() as session:
        session.add(
            Source(
                code="sample",
                name="Örnek",
                source_type="test",
                health_state="error",
                last_error_message="password=cok-gizli api_key=anahtar",
            )
        )
    log_path = paths.logs_dir / "musavir-gundem.jsonl"
    log_path.write_text(
        "önce\npassword=log-parolasi access_token=log-token\nsonra",
        encoding="utf-8",
    )

    bundle = create_diagnostic_bundle(paths, factory)

    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        combined = "\n".join(
            archive.read(name).decode("utf-8")
            for name in names
            if name.endswith((".json", ".jsonl"))
        )
        manifest = json.loads(archive.read("sistem.json"))
    assert "musavir.sqlite3" not in names
    assert "cok-gizli" not in combined
    assert "anahtar" not in combined
    assert "log-parolasi" not in combined
    assert "log-token" not in combined
    assert "***MASKELENDİ***" in combined
    assert manifest["database_integrity"] == "ok"
    assert manifest["included_bytes_per_log"] == MAX_LOG_BYTES


def test_maintenance_downloads_diagnostic_zip_and_removes_temporary_file(
    tmp_path: Path,
) -> None:
    factory, paths = _factory_and_paths(tmp_path)
    (paths.logs_dir / "musavir-gundem.jsonl").write_text("test logu", encoding="utf-8")

    with TestClient(create_app(factory, auth_enabled=False)) as client:
        response = client.post("/maintenance/diagnostics")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "musavir-gundem-tanilama-" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert {"sistem.json", "kaynak-sagligi.json"}.issubset(archive.namelist())
    assert list(paths.diagnostics_dir.iterdir()) == []
