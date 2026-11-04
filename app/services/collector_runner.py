from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.collectors.base import BaseCollector, RawItem
from app.db.models import Document, Run, Source, SourceAlert
from app.logging_config import bind_run_context, reset_run_context
from app.security.redaction import redact_text
from app.services.event_processing import attach_document_to_event
from app.services.notifications import dispatch_pending_alert_emails

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SourceDefinition:
    code: str
    name: str
    source_type: str
    priority: str = "P2"
    category: str = "genel"
    enabled: bool = True
    schedule: str | None = None
    empty_result_policy: str = "ignore"
    alert_after_failures: int = 3
    alert_after_empty_runs: int = 3
    persist_items: bool = True


@dataclass(frozen=True, slots=True)
class RunOutcome:
    run_id: str
    status: str
    items: tuple[RawItem, ...]
    health_state: str
    items_new: int = 0
    error_message: str | None = None


class CollectorRunner:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def run(self, definition: SourceDefinition, collector: BaseCollector) -> RunOutcome:
        run_id = str(uuid4())
        started_at = datetime.now(UTC)
        tokens = bind_run_context(run_id, definition.code)
        try:
            source_id = self._start_run(definition, run_id, started_at)
            logger.info("Kaynak çalıştırması başladı")
            try:
                items = tuple(collector.fetch())
            except Exception as exc:  # collectors must be isolated from each other
                safe_error = redact_text(str(exc))[:2000]
                logger.exception("Kaynak çalıştırması başarısız: %s", safe_error)
                health = self._finish_failure(
                    source_id=source_id,
                    run_id=run_id,
                    error_kind=type(exc).__name__,
                    error_message=safe_error,
                )
                dispatch_pending_alert_emails(self._session_factory, source_id=source_id)
                return RunOutcome(
                    run_id=run_id,
                    status="error",
                    items=(),
                    health_state=health,
                    error_message=safe_error,
                )

            new_count = (
                self._persist_items(source_id, items) if definition.persist_items else 0
            )
            health = self._finish_success(source_id, run_id, len(items), new_count)
            dispatch_pending_alert_emails(self._session_factory, source_id=source_id)
            logger.info(
                "Kaynak çalıştırması tamamlandı; bulunan=%d yeni=%d", len(items), new_count
            )
            return RunOutcome(run_id, "success", items, health, items_new=new_count)
        finally:
            reset_run_context(tokens)

    def _start_run(
        self, definition: SourceDefinition, run_id: str, started_at: datetime
    ) -> int:
        with self._session_factory.begin() as session:
            source = session.scalar(select(Source).where(Source.code == definition.code))
            if source is None:
                source = Source(
                    code=definition.code,
                    name=definition.name,
                    source_type=definition.source_type,
                    enabled=definition.enabled,
                    schedule=definition.schedule,
                )
                session.add(source)
                session.flush()
            source.name = definition.name
            source.source_type = definition.source_type
            source.priority = definition.priority
            source.category = definition.category
            source.empty_result_policy = definition.empty_result_policy
            source.alert_after_failures = definition.alert_after_failures
            source.alert_after_empty_runs = definition.alert_after_empty_runs
            source.last_run_at = started_at
            session.add(
                Run(id=run_id, source_id=source.id, started_at=started_at, status="running")
            )
            return source.id

    def _finish_success(
        self, source_id: int, run_id: str, item_count: int, new_count: int
    ) -> str:
        now = datetime.now(UTC)
        with self._session_factory.begin() as session:
            source = session.get(Source, source_id)
            run = session.get(Run, run_id)
            assert source is not None and run is not None
            source.consecutive_failures = 0
            source.last_success_at = now
            source.last_error_kind = None
            source.last_error_message = None
            if item_count == 0:
                source.consecutive_empty_runs += 1
            else:
                source.consecutive_empty_runs = 0
            source.health_state = self._success_health(source, item_count)
            run.finished_at = now
            run.status = "success"
            run.items_found = item_count
            run.items_new = new_count
            self._sync_alerts_after_success(session, source, run, now, item_count)
            return source.health_state

    def _persist_items(self, source_id: int, items: tuple[RawItem, ...]) -> int:
        now = datetime.now(UTC)
        new_count = 0
        with self._session_factory.begin() as session:
            source = session.get(Source, source_id)
            assert source is not None
            for item in items:
                url_hash = sha256(item.url.encode("utf-8")).hexdigest()
                document = session.scalar(
                    select(Document).where(Document.url_hash == url_hash)
                )
                published_at = item.published_at
                if published_at is not None and published_at.tzinfo is not None:
                    published_at = published_at.astimezone(UTC)
                if document is None:
                    document = Document(
                        source_id=source_id,
                        url=item.url,
                        url_hash=url_hash,
                        title=item.title,
                        summary_one_line=item.summary,
                        published_at=published_at,
                        fetched_at=now,
                        external_id=item.metadata.get("external_id"),
                        item_metadata=item.metadata,
                    )
                    session.add(document)
                    session.flush()
                    new_count += 1
                else:
                    document.title = item.title
                    document.summary_one_line = item.summary
                    document.published_at = published_at
                    document.fetched_at = now
                    document.item_metadata = item.metadata
                attach_document_to_event(session, document, source)
        return new_count

    def _finish_failure(
        self, source_id: int, run_id: str, error_kind: str, error_message: str
    ) -> str:
        now = datetime.now(UTC)
        with self._session_factory.begin() as session:
            source = session.get(Source, source_id)
            run = session.get(Run, run_id)
            assert source is not None and run is not None
            source.consecutive_failures += 1
            source.last_error_kind = error_kind
            source.last_error_message = error_message
            source.health_state = (
                "error"
                if source.consecutive_failures >= source.alert_after_failures
                else "warning"
            )
            run.finished_at = now
            run.status = "error"
            run.error_kind = error_kind
            run.error_message = error_message
            if source.health_state == "error":
                self._open_or_touch_alert(
                    session,
                    source,
                    run,
                    now,
                    "failure",
                    f"{source.name} art arda {source.consecutive_failures} kez başarısız oldu: "
                    f"{error_kind}: {error_message}",
                )
            return source.health_state

    @staticmethod
    def _success_health(source: Source, item_count: int) -> str:
        if item_count > 0 or source.empty_result_policy == "ignore":
            return "healthy"
        if source.consecutive_empty_runs >= source.alert_after_empty_runs:
            return "error"
        return "warning"

    def _sync_alerts_after_success(
        self,
        session: Session,
        source: Source,
        run: Run,
        now: datetime,
        item_count: int,
    ) -> None:
        self._resolve_alerts(session, source.id, now, alert_type="failure")
        if source.health_state == "error" and item_count == 0:
            self._open_or_touch_alert(
                session,
                source,
                run,
                now,
                "empty_result",
                f"{source.name} art arda {source.consecutive_empty_runs} çalıştırmada "
                "kayıt döndürmedi.",
            )
        elif item_count > 0 or source.empty_result_policy == "ignore":
            self._resolve_alerts(session, source.id, now, alert_type="empty_result")

    @staticmethod
    def _open_or_touch_alert(
        session: Session,
        source: Source,
        run: Run,
        now: datetime,
        alert_type: str,
        message: str,
    ) -> None:
        alert = session.scalar(
            select(SourceAlert).where(
                SourceAlert.source_id == source.id,
                SourceAlert.alert_type == alert_type,
                SourceAlert.status == "open",
            )
        )
        if alert is None:
            alert = SourceAlert(
                source_id=source.id,
                run_id=run.id,
                alert_type=alert_type,
                status="open",
                message=message,
                opened_at=now,
                last_seen_at=now,
            )
            session.add(alert)
            logger.error("Kaynak sağlık uyarısı açıldı: %s", message)
        else:
            alert.run_id = run.id
            alert.message = message
            alert.last_seen_at = now

    @staticmethod
    def _resolve_alerts(
        session: Session,
        source_id: int,
        now: datetime,
        *,
        alert_type: str | None = None,
    ) -> None:
        statement = select(SourceAlert).where(
            SourceAlert.source_id == source_id,
            SourceAlert.status == "open",
        )
        if alert_type is not None:
            statement = statement.where(SourceAlert.alert_type == alert_type)
        for alert in session.scalars(statement):
            alert.status = "resolved"
            alert.resolved_at = now
            alert.last_seen_at = now
            logger.info("Kaynak sağlık uyarısı kapandı: alert_id=%s", alert.id)

