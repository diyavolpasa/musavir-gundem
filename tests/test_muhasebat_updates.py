from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.muhasebat_updates import (
    MuhasebatPayloadError,
    MuhasebatUpdatesCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "muhasebat_posts.json"


def load_fixture() -> list[object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_muhasebat_api_shape() -> None:
    items = MuhasebatUpdatesCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "48646"
    assert items[0].metadata["category_ids"] == "12"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-09-30T11:05:57+03:00"
    assert items[0].url == (
        "https://muhasebat.hmb.gov.tr/duyuru/"
        "2026-yili-ocak-haziran-donemi-genel-yonetim-sektoru-mali-"
        "istatistikleri-yayimlandi"
    )
    assert items[1].summary == "Genel yönetim bütçe istatistikleri yayımlandı."


def test_fetch_uses_filtered_general_category() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = MuhasebatUpdatesCollector(
        client=client,
        api_url="https://muhasebat.hmb.gov.tr/portal/v2/posts",
        page_size=25,
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 1
    assert requests[0].url.params["category_name"] == "genel"
    assert requests[0].url.params["per_page"] == "25"


def test_rejects_changed_api_shape() -> None:
    with pytest.raises(MuhasebatPayloadError, match="kayıt listesi"):
        MuhasebatUpdatesCollector.parse_payload({"items": []})


def test_rejects_missing_required_fields() -> None:
    with pytest.raises(MuhasebatPayloadError, match="zorunlu alan"):
        MuhasebatUpdatesCollector.parse_payload([{"id": 1}])
