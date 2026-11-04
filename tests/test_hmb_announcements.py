from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.hmb_announcements import HmbAnnouncementsCollector, HmbPayloadError

FIXTURE = Path(__file__).parent / "fixtures" / "hmb_posts.json"


def load_fixture() -> list[object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_hmb_api_shape() -> None:
    items = HmbAnnouncementsCollector.parse_payload(
        load_fixture(),
        category="bakanlik-duyurulari",
    )

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "100324"
    assert items[0].metadata["category_ids"] == "436,18,20"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-13T16:56:41+03:00"
    assert items[0].summary == (
        "11-12 Nisan 2026 tarihlerinde yazılı bölümü yapılan sınava ilişkin "
        "evrak teslim bilgileri açıklanmıştır."
    )
    assert items[0].url == (
        "https://www.hmb.gov.tr/duyuru/"
        "vergi-mufettis-yardimciligi-evrak-teslimine-iliskin-duyuru-3"
    )


def test_fetch_combines_categories_and_deduplicates() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = HmbAnnouncementsCollector(
        client=client,
        api_url="https://www.hmb.gov.tr/portal/v2/posts",
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert {request.url.params["category_name"] for request in requests} == {
        "bakanlik-duyurulari",
        "basin-duyurulari",
    }
    assert all(request.url.params["per_page"] == "10" for request in requests)
    assert len(items) == 2


def test_rejects_changed_api_shape() -> None:
    with pytest.raises(HmbPayloadError, match="kayıt listesi"):
        HmbAnnouncementsCollector.parse_payload(
            {"items": []},
            category="bakanlik-duyurulari",
        )
