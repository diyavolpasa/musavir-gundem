from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Source
from app.services.google_trends import run_google_trends
from app.services.maintenance import run_daily_maintenance
from app.services.notifications import send_daily_digest
from app.services.source_execution import run_catalog_entry
from app.source_catalog import CatalogEntry, load_effective_catalog

logger = logging.getLogger(__name__)
ISTANBUL = ZoneInfo("Europe/Istanbul")
STARTUP_CATCHUP_LOOKBACK = timedelta(days=7)


def build_scheduler(session_factory: sessionmaker[Session]) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(
        timezone=ISTANBUL,
        executors={"default": ThreadPoolExecutor(max_workers=2)},
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 60 * 60,
        },
        daemon=True,
    )
    for entry in load_effective_catalog(session_factory).values():
        schedule = entry.definition.schedule
        if not entry.definition.enabled or not schedule or entry.definition.source_type == "demo":
            continue
        scheduler.add_job(
            _run_scheduled_source,
            trigger=CronTrigger.from_crontab(schedule, timezone=ISTANBUL),
            args=[session_factory, entry],
            id=f"source:{entry.definition.code}",
            name=entry.definition.name,
            replace_existing=True,
        )
    scheduler.add_job(
        _run_scheduled_trends,
        trigger=CronTrigger.from_crontab("10 8,17 * * *", timezone=ISTANBUL),
        args=[session_factory],
        id="trends:business_finance",
        name="Google Trends — İş & Finans",
        replace_existing=True,
    )
    scheduler.add_job(
        run_daily_maintenance,
        trigger=CronTrigger.from_crontab("30 3 * * *", timezone=ISTANBUL),
        args=[session_factory],
        id="maintenance:daily",
        name="Günlük yedekleme ve veri bakımı",
        replace_existing=True,
    )
    scheduler.add_job(
        send_daily_digest,
        trigger=CronTrigger.from_crontab("5 * * * *", timezone=ISTANBUL),
        args=[session_factory],
        id="notifications:daily_digest",
        name="Sabah gündem özeti",
        replace_existing=True,
    )
    return scheduler


def refresh_source_job(
    scheduler: BackgroundScheduler,
    session_factory: sessionmaker[Session],
    source_code: str,
) -> None:
    job_id = f"source:{source_code}"
    catalog = load_effective_catalog(session_factory)
    entry = catalog.get(source_code)
    if entry is None:
        raise ValueError(f"Bilinmeyen kaynak: {source_code}")
    schedule = entry.definition.schedule
    if (
        not entry.definition.enabled
        or not schedule
        or entry.definition.source_type == "demo"
    ):
        if scheduler.get_job(job_id) is not None:
            scheduler.remove_job(job_id)
        return
    scheduler.add_job(
        _run_scheduled_source,
        trigger=CronTrigger.from_crontab(schedule, timezone=ISTANBUL),
        args=[session_factory, entry],
        id=job_id,
        name=entry.definition.name,
        replace_existing=True,
    )


def missed_source_entries(
    session_factory: sessionmaker[Session],
    *,
    now: datetime | None = None,
) -> list[CatalogEntry]:
    current = now or datetime.now(ISTANBUL)
    cutoff = current - STARTUP_CATCHUP_LOOKBACK
    catalog = load_effective_catalog(session_factory)
    with session_factory() as session:
        last_runs = {
            source.code: source.last_run_at
            for source in session.scalars(select(Source)).all()
            if source.last_run_at is not None
        }

    missed: list[CatalogEntry] = []
    for code, entry in catalog.items():
        schedule = entry.definition.schedule
        last_run = last_runs.get(code)
        if (
            last_run is None
            or not entry.definition.enabled
            or not schedule
            or entry.definition.source_type == "demo"
        ):
            continue
        latest_fire = _latest_fire_time(schedule, cutoff=cutoff, now=current)
        if latest_fire is None:
            continue
        if last_run.tzinfo is None:
            last_run = last_run.replace(tzinfo=ZoneInfo("UTC"))
        if last_run.astimezone(ISTANBUL) < latest_fire:
            missed.append(entry)
    return missed


def run_startup_catchup(session_factory: sessionmaker[Session]) -> int:
    entries = missed_source_entries(session_factory)
    if not entries:
        logger.info("Açılış telafi taraması gerekmiyor")
        return 0
    logger.info("Açılışta %d kaçırılmış kaynak taranacak", len(entries))
    completed = 0
    for entry in entries:
        try:
            outcome = run_catalog_entry(session_factory, entry)
            if outcome is not None:
                completed += 1
        except Exception:
            logger.exception("Açılış telafi taraması başarısız: %s", entry.definition.code)
    logger.info("Açılış telafi taraması tamamlandı: %d/%d", completed, len(entries))
    return completed


def _latest_fire_time(
    schedule: str,
    *,
    cutoff: datetime,
    now: datetime,
) -> datetime | None:
    trigger = CronTrigger.from_crontab(schedule, timezone=ISTANBUL)
    previous: datetime | None = None
    cursor = cutoff
    latest: datetime | None = None
    while True:
        candidate = trigger.get_next_fire_time(previous, cursor)
        if candidate is None or candidate > now:
            return latest
        latest = candidate
        previous = candidate
        cursor = candidate


def _run_scheduled_source(
    session_factory: sessionmaker[Session], entry: CatalogEntry
) -> None:
    try:
        outcome = run_catalog_entry(session_factory, entry)
        if outcome is None:
            logger.info(
                "Kaynak zaten çalıştığı için zamanlanmış tekrar atlandı: %s",
                entry.definition.code,
            )
    except Exception:
        logger.exception(
            "Zamanlanmış kaynak işi collector dışında beklenmeyen bir hatayla durdu: %s",
            entry.definition.code,
        )


def _run_scheduled_trends(session_factory: sessionmaker[Session]) -> None:
    try:
        outcome = run_google_trends(session_factory)
        if outcome.status != "success":
            logger.error(
                "Zamanlanmış Google Trends işi başarısız: %s: %s",
                outcome.error_kind,
                outcome.error_message,
            )
    except Exception:
        logger.exception("Zamanlanmış Google Trends işi beklenmeyen bir hatayla durdu")

