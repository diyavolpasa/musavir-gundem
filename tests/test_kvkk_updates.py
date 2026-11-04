from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.kvkk_updates import KvkkPayloadError, KvkkUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "kvkk_updates.html"


def test_parses_and_classifies_official_kvkk_announcements() -> None:
    items = KvkkUpdatesCollector.parse_html(FIXTURE.read_text(encoding="utf-8"))

    assert len(items) == 3
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-08T00:00:00+03:00"
    assert items[0].metadata["external_id"] == "9044"
    assert items[0].metadata["document_type"] == "kurul_karari"
    assert items[0].summary == "KVKK · Kurul Kararı"
    assert items[1].metadata["document_type"] == "rehber"


def test_fetch_filters_personnel_announcements_with_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = KvkkUpdatesCollector(
        client=client,
        excluded_title_terms=("sınav", "personel alımı"),
    ).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 2
    assert all("Sınav" not in item.title for item in items)


def test_parses_self_closing_images_used_by_live_page() -> None:
    html = FIXTURE.read_text(encoding="utf-8").replace(
        'alt="İlke kararı">',
        'alt="İlke kararı"/>',
        1,
    )

    items = KvkkUpdatesCollector.parse_html(html)

    assert len(items) == 3
    assert items[0].metadata["external_id"] == "9044"


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(KvkkPayloadError, match="bulunamadı"):
        KvkkUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace(
        "8 Ekim 2026, Perşembe", "2026-10-08", 1
    )
    with pytest.raises(KvkkPayloadError, match="ayrıştırılamadı"):
        KvkkUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "https://www.kvkk.gov.tr/Icerik/9044/",
        "https://example.com/Icerik/9044/",
    )
    with pytest.raises(KvkkPayloadError, match="güvenli olmayan"):
        KvkkUpdatesCollector.parse_html(unsafe)
