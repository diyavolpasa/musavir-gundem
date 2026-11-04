from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import MaintenanceSettings, Source, TrendObservation, TrendRun
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.maintenance import (
    create_database_backup,
    list_backups,
    restore_database_backup,
    run_cleanup,
)
from app.web.app import create_app


def _factory(tmp_path: Path):
    engine = create_sqlite_engine(tmp_path / "data" / "maintenance.sqlite3")
    initialize_database(engine)
    return create_session_factory(engine)


def test_backup_and_restore_round_trip(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    with factory.begin() as session:
        session.add(Source(code="sample", name="İlk ad", source_type="test"))

    backup = create_database_backup(factory)
    with factory.begin() as session:
        session.scalar(select(Source).where(Source.code == "sample")).name = "Değişti"

    restore_point = restore_database_backup(factory, backup.name)
    with factory() as session:
        source = session.scalar(select(Source).where(Source.code == "sample"))

    assert source is not None
    assert source.name == "İlk ad"
    assert backup.path.exists()
    assert restore_point.path.exists()
    assert len(list_backups(factory)) == 2


def test_cleanup_applies_backup_log_and_trend_retention(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    for _ in range(3):
        create_database_backup(factory)

    old_date = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=90)
    with factory.begin() as session:
        settings = MaintenanceSettings(
            id=1,
            backup_retention_count=2,
            log_retention_days=30,
            trends_retention_days=30,
        )
        run = TrendRun(id="old-run", captured_at=old_date, status="success")
        observation = TrendObservation(
            run_id="old-run",
            query="banka",
            query_normalized="banka",
            started_at=old_date,
            status="active",
            captured_at=old_date,
        )
        session.add_all([settings, run, observation])

    result = run_cleanup(factory)
    with factory() as session:
        old_run = session.get(TrendRun, "old-run")

    assert result.backups_deleted == 1
    assert result.trend_runs_deleted == 1
    assert old_run is None
    assert len(list_backups(factory)) == 2


def test_maintenance_page_can_create_backup(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    with TestClient(create_app(factory, auth_enabled=False)) as client:
        page = client.get("/maintenance")
        created = client.post("/maintenance/backups", follow_redirects=False)

    assert page.status_code == 200
    assert "Yedekleme ve bakım" in page.text
    assert "Masaüstü çalışma ayarları" in page.text
    assert "kaçan taramalar" in page.text
    assert "Google Trends geçmişi" in page.text
    assert created.status_code == 303
    assert created.headers["location"] == "/maintenance?notice=backup-created"
    assert len(list_backups(factory)) == 1
