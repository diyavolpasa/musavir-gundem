from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.turmob_updates import TurmobPayloadError, TurmobUpdatesCollector

FIXTURES = Path(__file__).parent / "fixtures"
CIRCULARS_HTML = (FIXTURES / "turmob_circulars.html").read_text(encoding="utf-8")
ANNOUNCEMENTS_HTML = (FIXTURES / "turmob_announcements.html").read_text(encoding="utf-8")


def test_parses_circular_and_skips_undated_promotion() -> None:
    items = TurmobUpdatesCollector.parse_html(
        CIRCULARS_HTML,
        page_url="https://www.turmob.org.tr/Sirkuler",
        feed_kind="sirkuler",
        feed_name="Mevzuat Sirkülerleri",
    )

    assert len(items) == 1
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-13T00:00:00+03:00"
    assert items[0].metadata["topic"] == "Vergi"
    assert items[0].metadata["sequence"] == "116"
    assert items[0].summary == "TÜRMOB · Mevzuat Sirkülerleri · Vergi · No: 116"


def test_parses_announcement_shape() -> None:
    items = TurmobUpdatesCollector.parse_html(
        ANNOUNCEMENTS_HTML,
        page_url="https://www.turmob.org.tr/Haberler",
        feed_kind="duyuru",
        feed_name="Haberler ve Duyurular",
    )

    assert len(items) == 1
    assert items[0].title == "Makineler Hesaplar, Meslek Muhakeme Eder"
    assert items[0].metadata["external_id"] == "6850a12b-7cd0-403d-8733-3823d78d8d3a"
    assert items[0].summary == "TÜRMOB · Haberler ve Duyurular"


def test_fetch_combines_both_lists() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        html = CIRCULARS_HTML if request.url.path == "/Sirkuler" else ANNOUNCEMENTS_HTML
        return httpx.Response(200, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = TurmobUpdatesCollector(client=client)
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert len(items) == 2


def test_rejects_changed_page_shape() -> None:
    with pytest.raises(TurmobPayloadError, match="kayıtları bulunamadı"):
        TurmobUpdatesCollector.parse_html(
            "<html><body>bakım</body></html>",
            page_url="https://www.turmob.org.tr/Sirkuler",
            feed_kind="sirkuler",
            feed_name="Mevzuat Sirkülerleri",
        )
