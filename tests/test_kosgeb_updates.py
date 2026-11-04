from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.kosgeb_updates import KosgebPayloadError, KosgebUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "kosgeb_updates.html"


def test_parses_classifies_and_filters_official_support_results() -> None:
    items = KosgebUpdatesCollector.parse_html(
        FIXTURE.read_text(encoding="utf-8"),
        excluded_title_terms=("personel alımı", "elemanı alımı"),
        excluded_categories=("Slider",),
    )

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-12T00:00:00+03:00"
    assert items[0].metadata["external_id"] == "9499"
    assert items[0].summary == "KOSGEB · Destek Programı"
    assert items[1].metadata["document_type"] == "basvuru_donemi"
    assert items[1].metadata["source_description"] == "Yeni başvuru dönemi ilan edildi."


def test_fetch_uses_one_filtered_search_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = KosgebUpdatesCollector(
        client=client,
        query="destek",
        excluded_title_terms=("elemanı alımı",),
    ).fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].url.params["ara"] == "destek"
    assert len(items) == 2


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(KosgebPayloadError, match="bulunamadı"):
        KosgebUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace("Ekim", "October", 1)
    with pytest.raises(KosgebPayloadError, match="ay adı tanınmadı"):
        KosgebUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/site/tr/genel/detay/9499/", "https://example.com/site/tr/genel/detay/9499/", 1
    )
    with pytest.raises(KosgebPayloadError, match="güvenli olmayan"):
        KosgebUpdatesCollector.parse_html(unsafe)
