from __future__ import annotations

import json
import platform
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from app import __version__
from app.db.models import Run, Source, SourceAlert
from app.paths import AppPaths
from app.security.redaction import redact_text

MAX_LOG_FILES = 5
MAX_LOG_BYTES = 1024 * 1024


def create_diagnostic_bundle(
    paths: AppPaths, session_factory: sessionmaker[Session]
) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output = paths.diagnostics_dir / f"musavir-gundem-tanilama-{stamp}.zip"
    temp_dir = Path(tempfile.mkdtemp(prefix="musavir-gundem-diagnostics-"))
    try:
        manifest = {
            "created_at": datetime.now(UTC).isoformat(),
            "app_version": __version__,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "database_integrity": _database_integrity(paths.database),
            "included_log_file_limit": MAX_LOG_FILES,
            "included_bytes_per_log": MAX_LOG_BYTES,
        }
        (temp_dir / "sistem.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _write_health_snapshot(temp_dir, session_factory)
        _copy_sanitized_logs(paths.logs_dir, temp_dir / "logs")
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in temp_dir.rglob("*"):
                if file.is_file():
                    archive.write(file, file.relative_to(temp_dir))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return output


def _write_health_snapshot(temp_dir: Path, session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        sources = session.scalars(select(Source).order_by(Source.code)).all()
        runs = session.scalars(select(Run).order_by(desc(Run.started_at)).limit(100)).all()
        alerts = session.scalars(
            select(SourceAlert).order_by(desc(SourceAlert.last_seen_at)).limit(100)
        ).all()
        payload = {
            "sources": [
                {
                    "code": source.code,
                    "name": source.name,
                    "enabled": source.enabled,
                    "priority": source.priority,
                    "category": source.category,
                    "schedule": source.schedule,
                    "health_state": source.health_state,
                    "consecutive_failures": source.consecutive_failures,
                    "consecutive_empty_runs": source.consecutive_empty_runs,
                    "last_run_at": _iso(source.last_run_at),
                    "last_success_at": _iso(source.last_success_at),
                    "last_error_kind": source.last_error_kind,
                    "last_error_message": redact_text(source.last_error_message or "") or None,
                }
                for source in sources
            ],
            "recent_runs": [
                {
                    "id": run.id,
                    "source_id": run.source_id,
                    "started_at": _iso(run.started_at),
                    "finished_at": _iso(run.finished_at),
                    "status": run.status,
                    "items_found": run.items_found,
                    "items_new": run.items_new,
                    "error_kind": run.error_kind,
                    "error_message": redact_text(run.error_message or "") or None,
                }
                for run in runs
            ],
            "alerts": [
                {
                    "id": alert.id,
                    "source_id": alert.source_id,
                    "run_id": alert.run_id,
                    "alert_type": alert.alert_type,
                    "status": alert.status,
                    "message": redact_text(alert.message),
                    "opened_at": _iso(alert.opened_at),
                    "last_seen_at": _iso(alert.last_seen_at),
                    "resolved_at": _iso(alert.resolved_at),
                }
                for alert in alerts
            ],
        }
    (temp_dir / "kaynak-sagligi.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _copy_sanitized_logs(source_dir: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    sources = sorted(
        source_dir.glob("musavir-gundem.jsonl*"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )[:MAX_LOG_FILES]
    for source in sources:
        target = target_dir / source.name
        try:
            with source.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - MAX_LOG_BYTES))
                content = stream.read().decode("utf-8", errors="replace")
            if size > MAX_LOG_BYTES and "\n" in content:
                content = content.split("\n", 1)[1]
            target.write_text(redact_text(content), encoding="utf-8")
        except OSError:
            continue


def _database_integrity(path: Path) -> str:
    if not path.is_file():
        return "database_not_found"
    try:
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as connection:
            result = connection.execute("PRAGMA quick_check").fetchone()
    except sqlite3.Error as exc:
        return redact_text(f"error: {exc}")
    return str(result[0]) if result else "no_result"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None

