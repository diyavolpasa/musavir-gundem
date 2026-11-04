from __future__ import annotations

import re
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import Document, SavedFilter, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.security.auth import create_user
from app.web.app import create_app


def _make_app(tmp_path: Path) -> tuple[TestClient, object]:
    engine = create_sqlite_engine(tmp_path / "saved-filters.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC).replace(tzinfo=None)
    with session_factory.begin() as session:
        first = Source(
            code="gib_duyuru",
            name="GİB Güncel Duyurular",
            source_type="test",
            enabled=True,
        )
        second = Source(
            code="other",
            name="Diğer Kaynak",
            source_type="test",
            enabled=True,
        )
        session.add_all([first, second])
        session.flush()
        for source, suffix in ((first, "gib"), (second, "other")):
            url = f"https://example.test/{suffix}"
            session.add(
                Document(
                    source_id=source.id,
                    url=url,
                    url_hash=sha256(url.encode()).hexdigest(),
                    title=f"{suffix} kaydı",
                    published_at=now,
                    fetched_at=now,
                    item_metadata={},
                )
            )
    create_user(
        session_factory,
        username="misafir",
        password="12345678",
        role="viewer",
        display_name="Misafir",
    )
    create_user(
        session_factory,
        username="diger",
        password="12345678",
        role="viewer",
        display_name="Diğer Kullanıcı",
    )
    return TestClient(create_app(session_factory)), session_factory


def _login(client: TestClient, username: str) -> str:
    response = client.post(
        "/login",
        data={"username": username, "password": "12345678", "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match is not None
    return match.group(1)


def test_viewer_can_save_and_automatically_apply_a_private_default_filter(
    tmp_path: Path,
) -> None:
    client, session_factory = _make_app(tmp_path)
    with client:
        csrf = _login(client, "misafir")
        saved = client.post(
            "/filters/save",
            data={
                "csrf_token": csrf,
                "page_scope": "today",
                "filter_name": "Sadece GİB",
                "source_codes": "gib_duyuru",
                "hide_calendars": "true",
                "event_status": "new",
                "make_default": "true",
            },
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert "source=gib_duyuru" in saved.headers["location"]
        assert "hide_calendars=true" in saved.headers["location"]
        assert "event_status=new" in saved.headers["location"]

        automatic = client.get("/", follow_redirects=False)
        assert automatic.status_code == 303
        assert automatic.headers["location"] == saved.headers["location"]

        filtered = client.get(automatic.headers["location"])
        assert "gib kaydı" in filtered.text
        assert "other kaydı" not in filtered.text
        assert "Sadece GİB" in filtered.text
        assert "Varsayılan" in filtered.text

        with session_factory() as session:  # type: ignore[operator]
            saved_filter = session.scalar(select(SavedFilter))
            assert saved_filter is not None
            assert saved_filter.source_codes == ["gib_duyuru"]
            assert saved_filter.is_default is True
            assert saved_filter.event_status == "new"


def test_filters_are_user_private_and_have_no_application_count_limit(
    tmp_path: Path,
) -> None:
    client, session_factory = _make_app(tmp_path)
    with client:
        csrf = _login(client, "misafir")
        first_filter_id = None
        for index in range(30):
            response = client.post(
                "/filters/save",
                data={
                    "csrf_token": csrf,
                    "page_scope": "items",
                    "filter_name": f"Arşiv filtresi {index + 1}",
                    "source_codes": "gib_duyuru",
                    "hide_calendars": "false",
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
            if first_filter_id is None:
                match = re.search(r"saved_filter=(\d+)", response.headers["location"])
                assert match is not None
                first_filter_id = int(match.group(1))

        with session_factory() as session:  # type: ignore[operator]
            assert session.scalar(select(func.count(SavedFilter.id))) == 30

    other_client = TestClient(client.app)
    with other_client:
        _login(other_client, "diger")
        private_page = other_client.get("/items?clear=1")
        assert "Arşiv filtresi 1" not in private_page.text
        forbidden = other_client.get(
            f"/filters/{first_filter_id}/apply",
            follow_redirects=False,
        )
        assert forbidden.status_code == 404


def test_filter_can_be_updated_promoted_and_deleted(tmp_path: Path) -> None:
    client, session_factory = _make_app(tmp_path)
    with client:
        csrf = _login(client, "misafir")
        first = client.post(
            "/filters/save",
            data={
                "csrf_token": csrf,
                "page_scope": "items",
                "filter_name": "Birinci",
                "source_codes": "gib_duyuru",
            },
            follow_redirects=False,
        )
        second = client.post(
            "/filters/save",
            data={
                "csrf_token": csrf,
                "page_scope": "items",
                "filter_name": "İkinci",
                "source_codes": "other",
            },
            follow_redirects=False,
        )
        first_id = int(re.search(r"saved_filter=(\d+)", first.headers["location"])[1])  # type: ignore[index]
        second_id = int(re.search(r"saved_filter=(\d+)", second.headers["location"])[1])  # type: ignore[index]

        promoted = client.post(
            f"/filters/{second_id}/default",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert promoted.status_code == 303
        automatic = client.get("/items", follow_redirects=False)
        assert f"saved_filter={second_id}" in automatic.headers["location"]

        updated = client.post(
            "/filters/save",
            data={
                "csrf_token": csrf,
                "page_scope": "items",
                "filter_name": "İkinci",
                "source_codes": "gib_duyuru",
                "hide_calendars": "true",
            },
            follow_redirects=False,
        )
        assert f"saved_filter={second_id}" in updated.headers["location"]
        with session_factory() as session:  # type: ignore[operator]
            assert session.scalar(select(func.count(SavedFilter.id))) == 2

        deleted = client.post(
            f"/filters/{second_id}/delete",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert deleted.status_code == 303
        assert f"saved_filter={first_id}" in deleted.headers["location"]
        automatic_after_delete = client.get("/items", follow_redirects=False)
        assert f"saved_filter={first_id}" in automatic_after_delete.headers["location"]
