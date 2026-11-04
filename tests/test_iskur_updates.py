from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.iskur_updates import IskurPayloadError, IskurUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "iskur_updates.html"


def test_parses_and_classifies_official_iskur_announcements() -> None:
    items = IskurUpdatesCollector.parse_html(FIXTURE.read_text(encoding="utf-8"))

    assert len(items) == 3
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-09-04T00:00:00+03:00"
    assert items[0].metadata["document_type"] == "hibe_destegi"
    assert items[0].summary == "İŞKUR · Hibe ve Proje Desteği"
    assert items[1].metadata["document_type"] == "tesvik_destek"


def test_fetches_two_pages_filters_procurement_and_deduplicates() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = IskurUpdatesCollector(
        client=client,
        page_count=2,
        excluded_title_terms=("alımı", "ihale"),
    ).fetch()
    client.close()

    assert len(requests) == 2
    assert [request.url.params["page"] for request in requests] == ["1", "2"]
    assert len(items) == 2
    assert all("Alımı" not in item.title for item in items)


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(IskurPayloadError, match="bulunamadı"):
        IskurUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace("Eyl", "Sep", 1)
    with pytest.raises(IskurPayloadError, match="ay adı tanınmadı"):
        IskurUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/duyurular/2026-5-donemi-engelli-ve-eski-hukumlu-proje-basvurulari-basladi/",
        "https://example.com/proje/",
        1,
    )
    with pytest.raises(IskurPayloadError, match="güvenli olmayan"):
        IskurUpdatesCollector.parse_html(unsafe)
