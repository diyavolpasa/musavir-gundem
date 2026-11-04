from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Document, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.web.app import create_app


def _client(tmp_path: Path) -> TestClient:
    engine = create_sqlite_engine(tmp_path / "export.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory.begin() as session:
        first = Source(
            code="first",
            name="Birinci Kaynak",
            source_type="test",
            priority="P1",
            category="vergi",
        )
        second = Source(code="second", name="İkinci Kaynak", source_type="test")
        session.add_all([first, second])
        session.flush()
        session.add_all(
            [
                Document(
                    source_id=first.id,
                    url="https://example.test/kdv",
                    url_hash="first-doc",
                    title="KDV tevkifatı güncellendi",
                    summary_one_line="Yeni oran açıklandı.",
                    published_at=datetime(2026, 10, 19, 9, 30),
                    fetched_at=datetime(2026, 10, 19, 10, 0),
                ),
                Document(
                    source_id=second.id,
                    url="https://example.test/other",
                    url_hash="second-doc",
                    title="Başka bir duyuru",
                    published_at=datetime(2026, 10, 19, 8, 0),
                    fetched_at=datetime(2026, 10, 19, 10, 0),
                ),
            ]
        )
    return TestClient(create_app(factory, auth_enabled=False))


def test_filtered_csv_export_uses_same_source_filter(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get(
            "/exports/documents.csv?scope=items&date_from=2026-10-19&"
            "date_to=2026-10-19&source=first"
        )

    text = response.content.decode("utf-8-sig")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "KDV tevkifatı güncellendi" in text
    assert "19.10.2026 12:30" in text
    assert "Başka bir duyuru" not in text


def test_search_xlsx_export_is_valid_and_has_typed_dates(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/exports/documents.xlsx?scope=search&q=KDV")

    assert response.status_code == 200
    assert response.content.startswith(b"PK")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        styles = archive.read("xl/styles.xml").decode("utf-8")
    assert "xl/workbook.xml" in names
    assert "KDV tevkifatı güncellendi" in sheet
    assert "Başka bir duyuru" not in sheet
    assert '<c r="A2" s="2"><v>' in sheet
    assert "dd.mm.yyyy hh:mm" in styles


def test_items_page_shows_export_actions(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/items")

    assert response.status_code == 200
    assert "CSV indir" in response.text
    assert "Excel indir" in response.text
