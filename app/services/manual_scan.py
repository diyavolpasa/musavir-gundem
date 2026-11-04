from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock, Thread

from sqlalchemy.orm import Session, sessionmaker

from app.collectors.base import BaseCollector
from app.services.source_execution import run_catalog_entry
from app.source_catalog import CatalogEntry, build_collector, load_effective_catalog

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ManualScanSnapshot:
    running: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    current_source: str | None = None
    total: int = 0
    completed: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0


class ManualScanService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        catalog_loader: Callable[[], dict[str, CatalogEntry]] | None = None,
        collector_builder: Callable[[CatalogEntry], BaseCollector] = build_collector,
    ) -> None:
        self._session_factory = session_factory
        self._catalog_loader = catalog_loader or (
            lambda: load_effective_catalog(self._session_factory)
        )
        self._collector_builder = collector_builder
        self._lock = Lock()
        self._snapshot = ManualScanSnapshot()
        self._thread: Thread | None = None

    def start(self, source_codes: Sequence[str] | None = None) -> bool:
        with self._lock:
            if self._snapshot.running:
                return False
            requested_codes = set(source_codes) if source_codes is not None else None
            entries = [
                entry
                for entry in self._catalog_loader().values()
                if entry.definition.enabled and entry.definition.source_type != "demo"
                and (
                    requested_codes is None
                    or entry.definition.code in requested_codes
                )
            ]
            if not entries:
                raise ValueError("Taranacak etkin kaynak seçilmedi")
            self._snapshot = ManualScanSnapshot(
                running=True,
                started_at=datetime.now(UTC),
                total=len(entries),
            )
            self._thread = Thread(
                target=self._run,
                args=(entries,),
                name="manual-source-scan",
                daemon=True,
            )
            self._thread.start()
            return True

    def snapshot(self) -> ManualScanSnapshot:
        with self._lock:
            return self._snapshot

    def wait(self, timeout: float | None = None) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self, entries: list[CatalogEntry]) -> None:
        succeeded = failed = skipped = 0
        for index, entry in enumerate(entries, start=1):
            self._update(
                current_source=entry.definition.name,
                completed=index - 1,
                succeeded=succeeded,
                failed=failed,
                skipped=skipped,
            )
            try:
                outcome = run_catalog_entry(
                    self._session_factory,
                    entry,
                    collector_builder=self._collector_builder,
                )
                if outcome is None:
                    skipped += 1
                elif outcome.status == "success":
                    succeeded += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
                logger.exception(
                    "Manuel taramada kaynak beklenmeyen bir hatayla durdu: %s",
                    entry.definition.code,
                )
            self._update(
                completed=index,
                succeeded=succeeded,
                failed=failed,
                skipped=skipped,
            )

        with self._lock:
            self._snapshot = ManualScanSnapshot(
                running=False,
                started_at=self._snapshot.started_at,
                finished_at=datetime.now(UTC),
                total=len(entries),
                completed=len(entries),
                succeeded=succeeded,
                failed=failed,
                skipped=skipped,
            )

    def _update(self, **changes: object) -> None:
        with self._lock:
            current = self._snapshot
            values = {
                "running": current.running,
                "started_at": current.started_at,
                "finished_at": current.finished_at,
                "current_source": current.current_source,
                "total": current.total,
                "completed": current.completed,
                "succeeded": current.succeeded,
                "failed": current.failed,
                "skipped": current.skipped,
            }
            values.update(changes)
            self._snapshot = ManualScanSnapshot(**values)  # type: ignore[arg-type]
