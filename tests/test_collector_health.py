from pathlib import Path

from sqlalchemy import select

from app.collectors.base import BaseCollector, RawItem
from app.db.models import Document, SourceAlert
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.collector_runner import CollectorRunner, SourceDefinition


class EmptyCollector(BaseCollector):
    code = "empty"

    def fetch(self) -> list[RawItem]:
        return []


class FailingCollector(BaseCollector):
    code = "failing"

    def fetch(self) -> list[RawItem]:
        raise RuntimeError("password=never-store-this")


def make_runner(tmp_path: Path) -> CollectorRunner:
    engine = create_sqlite_engine(tmp_path / "test.sqlite3")
    initialize_database(engine)
    return CollectorRunner(create_session_factory(engine))


def test_empty_result_threshold_is_source_specific(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    definition = SourceDefinition(
        code="empty",
        name="Boş Kaynak",
        source_type="test",
        empty_result_policy="warn",
        alert_after_empty_runs=2,
    )
    assert runner.run(definition, EmptyCollector()).health_state == "warning"
    assert runner.run(definition, EmptyCollector()).health_state == "error"


def test_failure_is_isolated_and_secret_is_redacted(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    definition = SourceDefinition(
        code="failing",
        name="Hatalı Kaynak",
        source_type="test",
        alert_after_failures=1,
    )
    result = runner.run(definition, FailingCollector())
    assert result.status == "error"
    assert result.health_state == "error"
    assert "never-store-this" not in (result.error_message or "")


def test_threshold_opens_one_alert_and_recovery_resolves_it(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "alerts.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    definition = SourceDefinition(
        code="recoverable",
        name="Düzelebilen Kaynak",
        source_type="test",
        alert_after_failures=2,
    )

    runner.run(definition, FailingCollector())
    runner.run(definition, FailingCollector())
    runner.run(definition, FailingCollector())
    with session_factory() as session:
        alerts = session.scalars(select(SourceAlert)).all()
        assert len(alerts) == 1
        assert alerts[0].status == "open"

    class HealthyCollector(BaseCollector):
        code = "recoverable"

        def fetch(self) -> list[RawItem]:
            return [RawItem(url="https://example.invalid", title="Çalıştı")]

    runner.run(definition, HealthyCollector())
    with session_factory() as session:
        alert = session.scalar(select(SourceAlert))
        assert alert is not None
        assert alert.status == "resolved"


def test_documents_are_deduplicated_by_url(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "dedup.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    definition = SourceDefinition(code="demo", name="Demo", source_type="test")

    class OneItemCollector(BaseCollector):
        code = "demo"

        def fetch(self) -> list[RawItem]:
            return [RawItem(url="https://example.invalid/same", title="Aynı kayıt")]

    assert runner.run(definition, OneItemCollector()).items_new == 1
    assert runner.run(definition, OneItemCollector()).items_new == 0
    with session_factory() as session:
        assert len(session.scalars(select(Document)).all()) == 1


def test_non_persistent_source_keeps_health_run_without_archiving(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "live-only.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    definition = SourceDefinition(
        code="live-only",
        name="Anlık Kaynak",
        source_type="test",
        persist_items=False,
    )

    class LiveCollector(BaseCollector):
        code = "live-only"

        def fetch(self) -> list[RawItem]:
            return [RawItem(url="https://example.invalid/live", title="Anlık değer")]

    outcome = runner.run(definition, LiveCollector())
    assert outcome.status == "success"
    assert outcome.health_state == "healthy"
    assert outcome.items_new == 0
    assert len(outcome.items) == 1
    with session_factory() as session:
        assert session.scalar(select(Document)) is None


