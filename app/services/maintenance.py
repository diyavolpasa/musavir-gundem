from __future__ import annotations

import hashlib
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import MaintenanceSettings, TrendObservation, TrendRun
from app.db.session import initialize_database

logger = logging.getLogger(__name__)
BACKUP_PREFIX = "musavir-gundem-"
BACKUP_SUFFIX = ".sqlite3"


@dataclass(frozen=True, slots=True)
class BackupInfo:
    name: str
    path: Path
    size_bytes: int
    created_at: datetime
    sha256: str


@dataclass(frozen=True, slots=True)
class CleanupResult:
    backups_deleted: int = 0
    logs_deleted: int = 0
    trend_runs_deleted: int = 0


def database_path(session_factory: sessionmaker[Session]) -> Path:
    engine = _engine(session_factory)
    value = engine.url.database
    if not value:
        raise RuntimeError("SQLite veritabanı yolu bulunamadı")
    return Path(value).resolve()


def data_directories(session_factory: sessionmaker[Session]) -> tuple[Path, Path]:
    data_dir = database_path(session_factory).parent
    backups_dir = data_dir / "backups"
    logs_dir = data_dir / "logs"
    backups_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    return backups_dir, logs_dir


def get_settings(session: Session) -> MaintenanceSettings:
    settings = session.get(MaintenanceSettings, 1)
    if settings is None:
        settings = MaintenanceSettings(id=1)
        session.add(settings)
        session.flush()
    return settings


def create_database_backup(
    session_factory: sessionmaker[Session],
    *,
    reason: str = "manual",
) -> BackupInfo:
    engine = _engine(session_factory)
    database = database_path(session_factory)
    backups_dir, _logs_dir = data_directories(session_factory)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    safe_reason = "restore-point" if reason == "restore-point" else "backup"
    target = backups_dir / f"{BACKUP_PREFIX}{stamp}-{uuid4().hex[:8]}-{safe_reason}{BACKUP_SUFFIX}"
    temporary = target.with_suffix(target.suffix + ".tmp")
    engine.dispose()
    try:
        with closing(sqlite3.connect(database)) as source, closing(
            sqlite3.connect(temporary)
        ) as destination:
            source.backup(destination)
        _verify_database(temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("Veritabanı yedeği oluşturuldu: %s", target.name)
    return _backup_info(target)


def list_backups(session_factory: sessionmaker[Session]) -> list[BackupInfo]:
    backups_dir, _logs_dir = data_directories(session_factory)
    rows: list[BackupInfo] = []
    for path in backups_dir.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}"):
        if path.is_file():
            rows.append(_backup_info(path))
    return sorted(rows, key=lambda row: row.created_at, reverse=True)


def resolve_backup(session_factory: sessionmaker[Session], name: str) -> Path:
    if Path(name).name != name or not name.startswith(BACKUP_PREFIX) or not name.endswith(
        BACKUP_SUFFIX
    ):
        raise ValueError("Geçersiz yedek adı")
    backups_dir, _logs_dir = data_directories(session_factory)
    path = (backups_dir / name).resolve()
    if path.parent != backups_dir.resolve() or not path.is_file():
        raise FileNotFoundError(name)
    return path


def restore_database_backup(session_factory: sessionmaker[Session], name: str) -> BackupInfo:
    source_path = resolve_backup(session_factory, name)
    _verify_database(source_path)
    restore_point = create_database_backup(session_factory, reason="restore-point")
    engine = _engine(session_factory)
    engine.dispose()
    with closing(sqlite3.connect(source_path)) as source, closing(
        sqlite3.connect(database_path(session_factory))
    ) as destination:
        source.backup(destination)
    engine.dispose()
    initialize_database(engine)
    logger.warning(
        "Veritabanı yedekten geri yüklendi: %s; geri dönüş yedeği=%s",
        name,
        restore_point.name,
    )
    return restore_point


def delete_backup(session_factory: sessionmaker[Session], name: str) -> None:
    path = resolve_backup(session_factory, name)
    path.unlink()
    logger.info("Veritabanı yedeği silindi: %s", name)


def run_cleanup(session_factory: sessionmaker[Session]) -> CleanupResult:
    now = datetime.now(UTC)
    with session_factory.begin() as session:
        settings = get_settings(session)
        backup_limit = max(1, min(settings.backup_retention_count, 365))
        log_days = max(1, min(settings.log_retention_days, 3650))
        trends_days = max(0, min(settings.trends_retention_days, 3650))

    backups = list_backups(session_factory)
    deleted_backups = 0
    for backup in backups[backup_limit:]:
        backup.path.unlink(missing_ok=True)
        deleted_backups += 1

    _backups_dir, logs_dir = data_directories(session_factory)
    log_cutoff = now - timedelta(days=log_days)
    deleted_logs = 0
    for path in logs_dir.iterdir():
        if not path.is_file() or path.name == "musavir-gundem.jsonl":
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        if modified < log_cutoff:
            path.unlink(missing_ok=True)
            deleted_logs += 1

    deleted_trends = 0
    if trends_days:
        trend_cutoff = (now - timedelta(days=trends_days)).replace(tzinfo=None)
        with session_factory.begin() as session:
            old_ids = list(
                session.scalars(
                    select(TrendRun.id).where(TrendRun.captured_at < trend_cutoff)
                ).all()
            )
            if old_ids:
                session.execute(
                    delete(TrendObservation).where(TrendObservation.run_id.in_(old_ids))
                )
                result = session.execute(delete(TrendRun).where(TrendRun.id.in_(old_ids)))
                deleted_trends = int(result.rowcount or 0)

    result = CleanupResult(deleted_backups, deleted_logs, deleted_trends)
    logger.info(
        "Bakım temizliği tamamlandı: backups=%d logs=%d trend_runs=%d",
        result.backups_deleted,
        result.logs_deleted,
        result.trend_runs_deleted,
    )
    return result


def run_daily_maintenance(session_factory: sessionmaker[Session]) -> None:
    try:
        with session_factory.begin() as session:
            enabled = get_settings(session).automatic_backup_enabled
        if enabled:
            create_database_backup(session_factory, reason="automatic")
        run_cleanup(session_factory)
    except Exception:
        logger.exception("Günlük bakım işi başarısız oldu")


def _engine(session_factory: sessionmaker[Session]) -> Engine:
    engine = session_factory.kw.get("bind")
    if not isinstance(engine, Engine):
        raise RuntimeError("Veritabanı motoru bulunamadı")
    return engine


def _verify_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise ValueError("Yedek bütünlük kontrolünden geçemedi")


def _backup_info(path: Path) -> BackupInfo:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    stat = path.stat()
    return BackupInfo(
        name=path.name,
        path=path,
        size_bytes=stat.st_size,
        created_at=datetime.fromtimestamp(stat.st_mtime, UTC),
        sha256=digest.hexdigest(),
    )
