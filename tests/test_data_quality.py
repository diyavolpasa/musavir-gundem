from __future__ import annotations

from datetime import datetime
from hashlib import sha256

import httpx
from fastapi.testclient import TestClient

from app.db.models import Document, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.data_quality import run_data_quality_audit
from app.web.app import create_app


def _document(source_id: int, url: str, title: str, **kwargs: object) -> Document:
    return Document(
        source_id=source_id,
        url=url,
        url_hash=sha256(url.encode()).hexdigest(),
        title=title,
        published_at=kwargs.get("published_at", datetime(2026, 10, 1)),
        fetched_at=datetime(2026, 11, 1),
        item_metadata=kwargs.get("item_metadata", {}),
    )


def test_quality_audit_finds_duplicates_dates_and_missing_tbb_details(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "quality.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory.begin() as session:
        source = Source(
            code="tbb_istatistik",
            name="TBB",
            source_type="tbb_statistical_reports_html",
        )
        session.add(source)
        session.flush()
        session.add_all(
            [
                _document(
                    source.id,
                    "https://www.tbb.org.tr/report/1",
                    "Aynı Rapor",
                    item_metadata={"period_date": "2026-10-01"},
                ),
                _document(
                    source.id,
                    "https://www.tbb.org.tr/report/2",
                    "Aynı Rapor",
                    item_metadata={"period_date": "2026-10-02"},
                ),
            ]
        )
    with factory() as session:
        report = run_data_quality_audit(
            session, now=datetime(2026, 11, 3)
        )

    kinds = [issue.kind for issue in report.issues]
    assert report.duplicate_groups == 1
    assert "Olası mükerrer" in kinds
    assert "Eksik TBB türü" in kinds
    assert "Eksik rapor dosyası" in kinds
    assert "Dönem tarihi uyuşmazlığı" in kinds


def test_quality_audit_can_check_recent_official_links(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "links.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory.begin() as session:
        source = Source(code="tbb_istatistik", name="TBB", source_type="test")
        session.add(source)
        session.flush()
        session.add(
            _document(
                source.id,
                "https://www.tbb.org.tr/istatistiki-raporlar/test",
                "Rapor",
                item_metadata={"report_type": "Test", "attachments": [{"url": "x"}]},
            )
        )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    with factory() as session, httpx.Client(
        transport=httpx.MockTransport(handler)
    ) as client:
        report = run_data_quality_audit(session, check_links=True, client=client)

    assert report.checked_link_count == 1
    assert any(issue.kind == "Bozuk bağlantı" for issue in report.issues)


def test_quality_page_is_available_to_application_manager(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "quality-page.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)

    with TestClient(create_app(factory, auth_enabled=False)) as client:
        response = client.get("/data-quality")

    assert response.status_code == 200
    assert "Veri Kalitesi" in response.text
    assert "Otomatik olarak veri silinmez" in response.text
