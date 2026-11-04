from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Document, Event, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.security.auth import create_user
from app.web.app import create_app


def _application(tmp_path: Path):
    engine = create_sqlite_engine(tmp_path / "workflow.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    now = datetime.now(UTC).replace(tzinfo=None)
    with factory.begin() as session:
        source = Source(code="workflow", name="İş Akışı Kaynağı", source_type="test")
        session.add(source)
        session.flush()
        url = "https://example.test/workflow"
        session.add(
            Document(
                source_id=source.id,
                url=url,
                url_hash=sha256(url.encode()).hexdigest(),
                title="İş akışı için örnek vergi duyurusu",
                summary_one_line="Örnek olay açıklaması.",
                published_at=now,
                fetched_at=now,
                item_metadata={},
            )
        )
    create_user(
        factory,
        username="admin",
        password="ornek-guvenli-sifre-2026",
        role="admin",
        display_name="Yönetici",
    )
    create_user(
        factory,
        username="viewer",
        password="ornek-guvenli-sifre-2026",
        role="viewer",
        display_name="İzleyici",
    )
    app = create_app(factory)
    with factory() as session:
        event = session.scalar(select(Event))
        assert event is not None
        event_id = event.id
    return app, factory, event_id


def _login(client: TestClient, username: str) -> str:
    response = client.post(
        "/login",
        data={
            "username": username,
            "password": "ornek-guvenli-sifre-2026",
            "next": "/items?clear=1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/items?clear=1")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match is not None
    return match.group(1)


def test_admin_updates_event_status_and_filter_and_export_follow_it(tmp_path: Path) -> None:
    app, factory, event_id = _application(tmp_path)
    with TestClient(app) as client:
        csrf = _login(client, "admin")
        updated = client.post(
            f"/events/{event_id}/status",
            data={
                "csrf_token": csrf,
                "status": "important",
                "next": "/items?event_status=important&clear=1",
            },
            follow_redirects=False,
        )
        important = client.get("/items?event_status=important&clear=1")
        new_only = client.get("/items?event_status=new&clear=1")
        exported = client.get(
            "/exports/documents.csv?scope=items&event_status=important"
        )

    assert updated.status_code == 303
    assert updated.headers["location"] == "/items?event_status=important&clear=1"
    assert "İş akışı için örnek vergi duyurusu" in important.text
    assert "Önemli" in important.text
    assert "İş akışı için örnek vergi duyurusu" not in new_only.text
    assert "İş akışı için örnek vergi duyurusu" in exported.content.decode("utf-8-sig")
    with factory() as session:  # type: ignore[operator]
        assert session.get(Event, event_id).status == "important"  # type: ignore[union-attr]


def test_viewer_cannot_update_event_status(tmp_path: Path) -> None:
    app, factory, event_id = _application(tmp_path)
    with TestClient(app) as client:
        csrf = _login(client, "viewer")
        response = client.post(
            f"/events/{event_id}/status",
            data={"csrf_token": csrf, "status": "skipped", "next": "/"},
        )

    assert response.status_code == 403
    with factory() as session:  # type: ignore[operator]
        assert session.get(Event, event_id).status == "new"  # type: ignore[union-attr]


def test_existing_database_gets_saved_filter_status_column(tmp_path: Path) -> None:
    database = tmp_path / "old.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE saved_filters (id INTEGER PRIMARY KEY)")

    engine = create_sqlite_engine(database)
    initialize_database(engine)

    with sqlite3.connect(database) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(saved_filters)")
        }
        default = connection.execute(
            "SELECT dflt_value FROM pragma_table_info('saved_filters') "
            "WHERE name = 'event_status'"
        ).fetchone()
    assert "event_status" in columns
    assert default == ("'all'",)
