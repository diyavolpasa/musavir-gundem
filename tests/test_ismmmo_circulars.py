from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.ismmmo_circulars import IsmmmoCircularsCollector, IsmmmoPayloadError

FIXTURES = Path(__file__).parent / "fixtures"


def test_finds_current_archive_and_parses_unique_pdf_items() -> None:
    landing = (FIXTURES / "ismmmo_landing.html").read_text(encoding="utf-8")
    archive = (FIXTURES / "ismmmo_circulars.html").read_text(encoding="utf-8")

    archive_url = IsmmmoCircularsCollector.find_current_archive(landing)
    items = IsmmmoCircularsCollector.parse_archive(archive, page_url=archive_url)

    assert archive_url == "https://ismmmo.org.tr/Yayin/2026-Mevzuat-Sirkulerleri--17144"
    assert len(items) == 2
    assert items[0].metadata["external_id"] == "77-1"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-13T00:00:00+03:00"
    assert items[0].url.endswith("13102026_mevzuat_sirkuleri_77-1.pdf")


def test_fetch_uses_landing_and_discovered_archive() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        fixture = (
            "ismmmo_circulars.html"
            if "/Yayin/" in request.url.path
            else "ismmmo_landing.html"
        )
        return httpx.Response(200, text=(FIXTURES / fixture).read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = IsmmmoCircularsCollector(client=client).fetch()
    client.close()

    assert requested == [
        "https://ismmmo.org.tr/mevzuat",
        "https://ismmmo.org.tr/Yayin/2026-Mevzuat-Sirkulerleri--17144",
    ]
    assert len(items) == 2


def test_rejects_missing_archive_and_unsafe_pdf() -> None:
    with pytest.raises(IsmmmoPayloadError, match="arşivi bulunamadı"):
        IsmmmoCircularsCollector.find_current_archive("<html></html>")

    unsafe = """
    <a href="https://example.com/YAYINLAR/MevzuatSirkulerleri/a.pdf">
      <p>13.10.2026/77-1 -- Örnek</p>
    </a>
    """
    with pytest.raises(IsmmmoPayloadError, match="kayıtları bulunamadı"):
        IsmmmoCircularsCollector.parse_archive(
            unsafe,
            page_url="https://ismmmo.org.tr/Yayin/2026-Mevzuat-Sirkulerleri--17144",
        )


def test_accepts_current_main_site_pdf_location() -> None:
    html = """
    <a href="https://ismmmo.org.tr/MevzuatSirkulerleri/27112026_mevzuat_sirkuleri_90-1.pdf">
      <p>27.11.2026/90-1 -- Güncel mevzuat sirküleri</p>
    </a>
    """

    items = IsmmmoCircularsCollector.parse_archive(
        html,
        page_url="https://ismmmo.org.tr/Yayin/2026-Mevzuat-Sirkulerleri--17144",
    )

    assert len(items) == 1
    assert items[0].metadata["external_id"] == "90-1"
