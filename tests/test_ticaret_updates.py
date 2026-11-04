from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.ticaret_updates import TicaretPayloadError, TicaretUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "ticaret_updates.html"


def test_parses_and_classifies_home_page_announcements() -> None:
    items = TicaretUpdatesCollector.parse_html(FIXTURE.read_text(encoding="utf-8"))

    assert len(items) == 3
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-13T00:00:00+03:00"
    assert items[1].metadata["document_type"] == "sistem_duyurusu"
    assert items[1].summary == "Ticaret Bakanlığı · Sistem Duyurusu"
    assert items[1].url == (
        "https://ticaret.gov.tr/duyurular/"
        "merkezi-sicil-kayit-sistemi-mersisnde-yapilacak-teknik-alt-yapi-calismasi"
    )


def test_fetch_filters_exam_announcements_with_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = TicaretUpdatesCollector(
        client=client,
        excluded_title_terms=("sınav", "personel alımı"),
    ).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 2
    assert all("Sınav" not in item.title for item in items)


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(TicaretPayloadError, match="bulunamadı"):
        TicaretUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace(
        "13 Ekim 2026", "2026-10-13", 1
    )
    with pytest.raises(TicaretPayloadError, match="ayrıştırılamadı"):
        TicaretUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "https://tagm.ticaret.gov.tr/haberler/", "https://example.com/", 1
    )
    with pytest.raises(TicaretPayloadError, match="güvenli olmayan"):
        TicaretUpdatesCollector.parse_html(unsafe)
