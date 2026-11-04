from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.sgk_announcements import SgkAnnouncementsCollector, SgkPayloadError

FIXTURE = Path(__file__).parent / "fixtures" / "sgk_announcements.html"


def load_fixture() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parses_official_announcement_card_shape() -> None:
    items = SgkAnnouncementsCollector.parse_html(
        load_fixture(),
        page_url="https://www.sgk.gov.tr/duyuru",
    )

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-09T00:00:00+03:00"
    assert items[0].title.startswith("Yurt Dışından")
    assert items[0].summary == "Yayımlayan birim: GENEL SAĞLIK SİGORTASI GENEL MÜDÜRLÜĞÜ"
    assert items[0].metadata["department"] == "GENEL SAĞLIK SİGORTASI GENEL MÜDÜRLÜĞÜ"
    assert items[0].url.startswith("https://www.sgk.gov.tr/duyuru/detay/")


def test_fetch_uses_single_list_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SgkAnnouncementsCollector(
        client=client,
        list_url="https://www.sgk.gov.tr/duyuru",
    )
    assert len(collector.fetch()) == 2
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/duyuru"
    client.close()


def test_rejects_changed_page_shape() -> None:
    with pytest.raises(SgkPayloadError, match="kartları bulunamadı"):
        SgkAnnouncementsCollector.parse_html(
            "<html><body>bakım</body></html>",
            page_url="https://www.sgk.gov.tr/duyuru",
        )
