from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from app.db.models import (
    NotificationDelivery,
    NotificationSettings,
    Run,
    Source,
    SourceAlert,
)
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services import notifications


def make_alert_database(tmp_path: Path):
    engine = create_sqlite_engine(tmp_path / "notifications.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    now = datetime.now(UTC)
    with factory.begin() as session:
        source = Source(code="gib", name="GİB", source_type="test")
        session.add(source)
        session.flush()
        run = Run(id="run-1", source_id=source.id, started_at=now, status="error")
        session.add(run)
        session.flush()
        session.add(
            SourceAlert(
                source_id=source.id,
                run_id=run.id,
                alert_type="failure",
                status="open",
                message="Kaynak üç kez başarısız oldu",
                opened_at=now,
                last_seen_at=now,
            )
        )
        session.add(
            NotificationSettings(
                id=1,
                email_enabled=True,
                recipient_email="user@example.test",
                smtp_host="smtp.example.test",
                sender_email="app@example.test",
            )
        )
    return factory


def test_open_and_resolved_alert_email_is_sent_once(
    tmp_path: Path, monkeypatch
) -> None:
    factory = make_alert_database(tmp_path)
    sent: list[str] = []
    monkeypatch.setattr(
        notifications,
        "_send_email",
        lambda _settings, subject, _body: sent.append(subject),
    )

    assert notifications.dispatch_pending_alert_emails(factory) == 1
    assert notifications.dispatch_pending_alert_emails(factory) == 0
    with factory.begin() as session:
        alert = session.scalar(select(SourceAlert))
        assert alert is not None
        alert.status = "resolved"
        alert.resolved_at = datetime.now(UTC)

    assert notifications.dispatch_pending_alert_emails(factory) == 1
    assert len(sent) == 2
    with factory() as session:
        deliveries = session.scalars(select(NotificationDelivery)).all()
        assert {delivery.event_type for delivery in deliveries} == {"opened", "resolved"}
        assert all(delivery.status == "sent" for delivery in deliveries)


def test_source_can_be_excluded_from_notifications(tmp_path: Path, monkeypatch) -> None:
    factory = make_alert_database(tmp_path)
    sent: list[str] = []
    monkeypatch.setattr(
        notifications,
        "_send_email",
        lambda _settings, subject, _body: sent.append(subject),
    )
    with factory.begin() as session:
        source = session.scalar(select(Source))
        assert source is not None
        notifications.set_source_notifications(session, source.id, False)

    assert notifications.dispatch_pending_alert_emails(factory) == 0
    assert sent == []


def test_smtp_failure_is_recorded_without_raising(tmp_path: Path, monkeypatch) -> None:
    factory = make_alert_database(tmp_path)

    def fail(*_args):
        raise OSError("SMTP erişilemiyor")

    monkeypatch.setattr(notifications, "_send_email", fail)
    assert notifications.dispatch_pending_alert_emails(factory) == 0
    with factory() as session:
        delivery = session.scalar(select(NotificationDelivery))
        assert delivery is not None
        assert delivery.status == "failed"
        assert "SMTP erişilemiyor" in (delivery.last_error or "")
