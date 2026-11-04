from pathlib import Path

from sqlalchemy import select

from app.db.models import Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.scheduler_service import build_scheduler, refresh_source_job
from app.source_catalog import load_effective_catalog, sync_catalog


def test_catalog_sync_preserves_user_managed_settings(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "source-settings.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    sync_catalog(factory)

    with factory.begin() as session:
        source = session.scalar(select(Source).where(Source.code == "gib_duyuru"))
        assert source is not None
        source.enabled = False
        source.schedule = None

    sync_catalog(factory)
    effective = load_effective_catalog(factory)["gib_duyuru"].definition

    assert effective.enabled is False
    assert effective.schedule is None


def test_scheduler_job_follows_user_managed_source_state(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "source-scheduler.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    sync_catalog(factory)
    scheduler = build_scheduler(factory)

    assert scheduler.get_job("source:gib_duyuru") is not None
    with factory.begin() as session:
        source = session.scalar(select(Source).where(Source.code == "gib_duyuru"))
        assert source is not None
        source.enabled = False
    refresh_source_job(scheduler, factory, "gib_duyuru")
    assert scheduler.get_job("source:gib_duyuru") is None

    with factory.begin() as session:
        source = session.scalar(select(Source).where(Source.code == "gib_duyuru"))
        assert source is not None
        source.enabled = True
        source.schedule = "0 8 * * *"
    refresh_source_job(scheduler, factory, "gib_duyuru")
    assert scheduler.get_job("source:gib_duyuru") is not None
