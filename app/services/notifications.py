from __future__ import annotations

import logging
import os
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    DigestDelivery,
    Event,
    NotificationDelivery,
    NotificationSettings,
    NotificationSourcePreference,
    Source,
    SourceAlert,
)
from app.security.redaction import redact_text

logger = logging.getLogger(__name__)
ISTANBUL = ZoneInfo("Europe/Istanbul")
SMTP_PASSWORD_ENV = "MUSAVIR_GUNDEM_SMTP_PASSWORD"


def get_notification_settings(session: Session) -> NotificationSettings:
    settings = session.get(NotificationSettings, 1)
    if settings is None:
        settings = NotificationSettings(id=1)
        session.add(settings)
        session.flush()
    return settings


def source_notifications_enabled(session: Session, source_id: int) -> bool:
    preference = session.scalar(
        select(NotificationSourcePreference).where(
            NotificationSourcePreference.source_id == source_id
        )
    )
    return preference is None or preference.enabled


def set_source_notifications(session: Session, source_id: int, enabled: bool) -> None:
    preference = session.scalar(
        select(NotificationSourcePreference).where(
            NotificationSourcePreference.source_id == source_id
        )
    )
    if preference is None:
        session.add(NotificationSourcePreference(source_id=source_id, enabled=enabled))
    else:
        preference.enabled = enabled


def smtp_password_configured() -> bool:
    return bool(os.environ.get(SMTP_PASSWORD_ENV, "").strip())


def _send_email(settings: NotificationSettings, subject: str, body: str) -> None:
    recipient = (settings.recipient_email or "").strip()
    host = (settings.smtp_host or "").strip()
    sender = (settings.sender_email or settings.smtp_username or "").strip()
    if not recipient or not host or not sender:
        raise ValueError("E-posta alıcısı, SMTP sunucusu ve gönderen adresi gerekli")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)

    password = os.environ.get(SMTP_PASSWORD_ENV, "")
    with smtplib.SMTP(host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_use_tls:
            smtp.starttls()
        if settings.smtp_username:
            if not password:
                raise ValueError(f"{SMTP_PASSWORD_ENV} ortam değişkeni tanımlı değil")
            smtp.login(settings.smtp_username, password)
        smtp.send_message(message)


def send_test_email(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        settings = get_notification_settings(session)
        _send_email(
            settings,
            "Müşavir Gündem e-posta testi",
            "E-posta bildirim ayarlarınız başarıyla doğrulandı.",
        )


def dispatch_pending_alert_emails(
    session_factory: sessionmaker[Session],
    *,
    source_id: int | None = None,
) -> int:
    sent = 0
    with session_factory.begin() as session:
        settings = get_notification_settings(session)
        if not settings.email_enabled:
            return 0
        statement = (
            select(SourceAlert, Source)
            .join(Source, Source.id == SourceAlert.source_id)
            .order_by(SourceAlert.last_seen_at)
        )
        if source_id is not None:
            statement = statement.where(SourceAlert.source_id == source_id)
        rows = session.execute(statement).all()
        for alert, source in rows:
            if not source_notifications_enabled(session, source.id):
                continue
            event_type = "opened" if alert.status == "open" else "resolved"
            delivery = session.scalar(
                select(NotificationDelivery).where(
                    NotificationDelivery.alert_id == alert.id,
                    NotificationDelivery.event_type == event_type,
                )
            )
            if delivery is not None and delivery.status == "sent":
                continue
            if delivery is None:
                delivery = NotificationDelivery(
                    alert_id=alert.id,
                    event_type=event_type,
                    status="pending",
                    attempts=0,
                )
                session.add(delivery)
            delivery.attempts += 1
            subject_state = "Uyarı" if event_type == "opened" else "Düzeldi"
            subject = f"Müşavir Gündem · {subject_state}: {source.name}"
            body = (
                f"Kaynak: {source.name}\n"
                f"Durum: {'Açık uyarı' if event_type == 'opened' else 'Çözüldü'}\n"
                f"Tür: {alert.alert_type}\n"
                f"Açıklama: {alert.message}\n"
                f"Son görülme: {alert.last_seen_at.isoformat()}\n"
            )
            try:
                _send_email(settings, subject, body)
            except Exception as exc:  # SMTP failure must never break collection
                delivery.status = "failed"
                delivery.last_error = redact_text(str(exc))[:1000]
                logger.exception(
                    "Kaynak uyarısı e-postası gönderilemedi: alert_id=%s", alert.id
                )
            else:
                delivery.status = "sent"
                delivery.sent_at = datetime.now(UTC)
                delivery.last_error = None
                sent += 1
    return sent


def send_daily_digest(
    session_factory: sessionmaker[Session],
    *,
    force: bool = False,
) -> bool:
    now = datetime.now(UTC)
    local_date = now.astimezone(ISTANBUL).date().isoformat()
    with session_factory.begin() as session:
        settings = get_notification_settings(session)
        if not settings.digest_enabled and not force:
            return False
        if now.astimezone(ISTANBUL).hour < settings.digest_hour and not force:
            return False
        existing = session.scalar(
            select(DigestDelivery).where(DigestDelivery.digest_date == local_date)
        )
        if existing is not None and existing.status == "sent" and not force:
            return False
        if existing is None:
            existing = DigestDelivery(digest_date=local_date)
            session.add(existing)
        events = session.scalars(
            select(Event)
            .where(Event.last_seen_at >= now - timedelta(hours=24))
            .order_by(desc(Event.score), desc(Event.last_seen_at))
            .limit(10)
        ).all()
        alerts = [
            alert
            for alert in session.scalars(
                select(SourceAlert)
                .where(SourceAlert.status == "open")
                .order_by(desc(SourceAlert.last_seen_at))
            ).all()
            if source_notifications_enabled(session, alert.source_id)
        ]
        event_lines = [f"- [{event.score}/100] {event.title}" for event in events]
        alert_lines = [f"- {alert.message}" for alert in alerts]
        body = "\n".join(
            [
                f"Müşavir Gündem sabah özeti · {local_date}",
                "",
                f"Son 24 saatin öne çıkan {len(events)} olayı:",
                *(event_lines or ["- Yeni olay bulunmuyor."]),
                "",
                f"Açık kaynak uyarıları ({len(alerts)}):",
                *(alert_lines or ["- Açık uyarı yok."]),
            ]
        )
        try:
            _send_email(settings, f"Müşavir Gündem sabah özeti · {local_date}", body)
        except Exception as exc:
            existing.status = "failed"
            existing.last_error = redact_text(str(exc))[:1000]
            existing.event_count = len(events)
            existing.alert_count = len(alerts)
            logger.exception("Sabah özeti gönderilemedi")
            return False
        existing.status = "sent"
        existing.sent_at = now
        existing.last_error = None
        existing.event_count = len(events)
        existing.alert_count = len(alerts)
        return True
