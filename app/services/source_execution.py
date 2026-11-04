from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.collectors.base import BaseCollector
from app.db.models import Document, Source
from app.services.collector_runner import CollectorRunner, RunOutcome
from app.source_catalog import CatalogEntry, build_collector

_active_guard = Lock()
_active_sources: set[str] = set()


def run_catalog_entry(
    session_factory: sessionmaker[Session],
    entry: CatalogEntry,
    *,
    collector_builder: Callable[[CatalogEntry], BaseCollector] = build_collector,
) -> RunOutcome | None:
    """Run one source unless the same source is already being collected."""
    code = entry.definition.code
    with _active_guard:
        if code in _active_sources:
            return None
        _active_sources.add(code)
    try:
        runtime_entry = _runtime_entry(session_factory, entry)
        return CollectorRunner(session_factory).run(
            entry.definition,
            collector_builder(runtime_entry),
        )
    finally:
        with _active_guard:
            _active_sources.discard(code)


def _runtime_entry(
    session_factory: sessionmaker[Session], entry: CatalogEntry
) -> CatalogEntry:
    if not entry.options.get("initial_backfill"):
        return entry
    required_version = max(1, int(entry.options.get("backfill_version", 1)))
    with session_factory() as session:
        document_metadata = session.scalars(
            select(Document.item_metadata)
            .join(Source, Source.id == Document.source_id)
            .where(Source.code == entry.definition.code)
        ).all()
        backfill_completed = any(
            isinstance(metadata, dict)
            and (
                int(metadata.get("initial_backfill_version", 0) or 0)
                >= required_version
                or (
                    required_version == 1
                    and metadata.get("initial_backfill_completed") is True
                )
            )
            for metadata in document_metadata
        )
    return replace(
        entry,
        options={**entry.options, "_initial_backfill_active": not backfill_completed},
    )
