from __future__ import annotations

from app.collectors.base import BaseCollector, RawItem
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.collector_runner import SourceDefinition
from app.services.source_execution import run_catalog_entry
from app.source_catalog import CatalogEntry


class _OneItemCollector(BaseCollector):
    code = "backfill_test"

    def __init__(self, *, backfill: bool) -> None:
        self._backfill = backfill

    def fetch(self) -> list[RawItem]:
        return [
            RawItem(
                url="https://example.invalid/report/1",
                title="Rapor",
                metadata={"initial_backfill_completed": self._backfill},
            )
        ]


def test_initial_backfill_is_enabled_only_until_first_document_is_saved(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "app.db")
    initialize_database(engine)
    factory = create_session_factory(engine)
    entry = CatalogEntry(
        definition=SourceDefinition(
            code="backfill_test", name="Backfill Test", source_type="test"
        ),
        options={"initial_backfill": True},
    )
    flags: list[bool] = []

    def builder(runtime_entry: CatalogEntry) -> BaseCollector:
        active = bool(runtime_entry.options.get("_initial_backfill_active"))
        flags.append(active)
        return _OneItemCollector(backfill=active)

    assert run_catalog_entry(factory, entry, collector_builder=builder) is not None
    assert run_catalog_entry(factory, entry, collector_builder=builder) is not None
    assert flags == [True, False]
