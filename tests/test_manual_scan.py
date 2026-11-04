from __future__ import annotations

from pathlib import Path

from app.collectors.base import BaseCollector, RawItem
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.collector_runner import SourceDefinition
from app.services.manual_scan import ManualScanService
from app.source_catalog import CatalogEntry


class SuccessfulCollector(BaseCollector):
    code = "manual"

    def fetch(self) -> list[RawItem]:
        return [RawItem(url="https://example.invalid/manual", title="Manuel kayıt")]


def test_manual_scan_runs_enabled_sources_in_background(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "manual.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    entry = CatalogEntry(
        definition=SourceDefinition(
            code="manual",
            name="Manuel Kaynak",
            source_type="test",
        ),
        options={},
    )
    service = ManualScanService(
        factory,
        catalog_loader=lambda: {"manual": entry},
        collector_builder=lambda _entry: SuccessfulCollector(),
    )

    assert service.start() is True
    service.wait(timeout=5)
    snapshot = service.snapshot()

    assert snapshot.running is False
    assert snapshot.total == 1
    assert snapshot.completed == 1
    assert snapshot.succeeded == 1
    assert snapshot.failed == 0


def test_manual_scan_runs_only_selected_sources(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "selected-manual.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    entries = {
        code: CatalogEntry(
            definition=SourceDefinition(code=code, name=name, source_type="test"),
            options={},
        )
        for code, name in (("first", "Birinci Kaynak"), ("second", "İkinci Kaynak"))
    }
    built: list[str] = []

    def build(entry: CatalogEntry) -> SuccessfulCollector:
        built.append(entry.definition.code)
        return SuccessfulCollector()

    service = ManualScanService(
        factory,
        catalog_loader=lambda: entries,
        collector_builder=build,
    )

    assert service.start(["second"]) is True
    service.wait(timeout=5)

    assert built == ["second"]
    assert service.snapshot().total == 1
