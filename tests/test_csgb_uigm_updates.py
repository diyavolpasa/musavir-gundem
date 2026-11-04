from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.csgb_uigm_updates import (
    CsgbUigmPayloadError,
    CsgbUigmUpdatesCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "csgb_uigm_updates.html"


def test_parses_and_classifies_official_uigm_announcements() -> None:
    items = CsgbUigmUpdatesCollector.parse_html(FIXTURE.read_text(encoding="utf-8"))

    assert len(items) == 3
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-09-17T00:00:00+03:00"
    assert items[0].metadata["external_id"] == "17092026"
    assert items[0].metadata["document_type"] == "muafiyet"
    assert items[0].summary == "ÇSGB UİGM · Çalışma İzni Muafiyeti"
    assert items[1].metadata["document_type"] == "calisma_izni"


def test_fetch_filters_procurement_announcements_with_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = CsgbUigmUpdatesCollector(
        client=client,
        excluded_title_terms=("ihale", "mal alımı"),
    ).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 2
    assert all("İhale" not in item.title for item in items)


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(CsgbUigmPayloadError, match="bulunamadı"):
        CsgbUigmUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace("Eylül", "September", 1)
    with pytest.raises(CsgbUigmPayloadError, match="ay adı tanınmadı"):
        CsgbUigmUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/uigm/duyurular/17092026/", "https://example.com/17092026/", 1
    )
    with pytest.raises(CsgbUigmPayloadError, match="güvenli olmayan"):
        CsgbUigmUpdatesCollector.parse_html(unsafe)
