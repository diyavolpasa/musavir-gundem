from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Run, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.security.auth import create_user
from app.web.app import create_app


def _factory(tmp_path: Path):
    engine = create_sqlite_engine(tmp_path / "run-history.sqlite3")
    initialize_database(engine)
    return create_session_factory(engine)


def test_run_history_filters_rows_and_redacts_error_details(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    now = datetime.now(UTC).replace(tzinfo=None)
    with factory.begin() as session:
        first = Source(code="first", name="Birinci Kaynak", source_type="test")
        second = Source(code="second", name="İkinci Kaynak", source_type="test")
        session.add_all([first, second])
        session.flush()
        session.add_all(
            [
                Run(
                    id="success-run",
                    source_id=first.id,
                    started_at=now - timedelta(minutes=4),
                    finished_at=now - timedelta(minutes=3),
                    status="success",
                    items_found=8,
                    items_new=3,
                ),
                Run(
                    id="error-run",
                    source_id=second.id,
                    started_at=now - timedelta(minutes=2),
                    finished_at=now - timedelta(minutes=1),
                    status="error",
                    error_kind="RuntimeError",
                    error_message="password=acik-parola bağlantı kurulamadı",
                ),
            ]
        )

    with TestClient(create_app(factory, auth_enabled=False)) as client:
        page = client.get("/runs?status=error&date_from=&date_to=")

    assert page.status_code == 200
    assert "Çalışma geçmişi" in page.text
    history = page.text.split('<div class="run-history-list">', 1)[1]
    assert "İkinci Kaynak" in history
    assert "Birinci Kaynak" not in history
    assert "RuntimeError" in history
    assert "bağlantı kurulamadı" in history
    assert "acik-parola" not in history
    assert "***MASKELENDİ***" in history


def test_run_history_rejects_invalid_date_without_querying(tmp_path: Path) -> None:
    factory = _factory(tmp_path)

    with TestClient(create_app(factory, auth_enabled=False)) as client:
        page = client.get("/runs?date_from=yanlis&date_to=2026-11-03")

    assert page.status_code == 200
    assert "Başlangıç için geçerli bir tarih seçin." in page.text
    assert "Bu filtrelere uygun çalışma kaydı bulunamadı." in page.text


def test_viewer_cannot_open_run_history(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    create_user(
        factory,
        username="viewer",
        password="ornek-guvenli-sifre-2026",
        role="viewer",
        display_name="Salt Okunur",
    )

    with TestClient(create_app(factory)) as client:
        login = client.post(
            "/login",
            data={
                "username": "viewer",
                "password": "ornek-guvenli-sifre-2026",
                "next": "/runs",
            },
            follow_redirects=False,
        )
        page = client.get("/runs")

    assert login.status_code == 303
    assert page.status_code == 403
