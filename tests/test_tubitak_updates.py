from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.tubitak_updates import TubitakPayloadError, TubitakUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "tubitak_updates.html"


def test_parses_and_keeps_business_support_announcements() -> None:
    items = TubitakUpdatesCollector.parse_html(
        FIXTURE.read_text(encoding="utf-8"),
        included_terms=("kobi", "girişim", "yatırım"),
    )

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-13T09:18:15+03:00"
    assert items[0].metadata["document_type"] == "cagri_sonucu"
    assert items[0].summary == "TÜBİTAK · Çağrı Sonucu"
    assert items[1].metadata["document_type"] == "sanayi_kobi"


def test_fetch_uses_one_request_and_applies_filters() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = TubitakUpdatesCollector(
        client=client,
        included_terms=("kobi", "girişim", "yatırım"),
    ).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 2


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(TubitakPayloadError, match="bulunamadı"):
        TubitakUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace(
        "2026-10-13T09:18:15+03:00", "13 Ekim 2026", 1
    )
    with pytest.raises(TubitakPayloadError, match="ayrıştırılamadı"):
        TubitakUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/tr/duyuru/bigg-yatirim-2026-yili-1-cagrisinin-sonuclari-belli-oldu",
        "https://example.com/tr/duyuru/bigg",
        1,
    )
    with pytest.raises(TubitakPayloadError, match="güvenli olmayan"):
        TubitakUpdatesCollector.parse_html(unsafe)
