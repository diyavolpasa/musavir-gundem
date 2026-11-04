from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.tuik_press_releases import (
    TuikPayloadError,
    TuikPressReleaseCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tuik_press_latest.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_latest_press_release_shape() -> None:
    items = TuikPressReleaseCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].title == "Tarım Ürünleri Üretici Fiyat Endeksi — Eylül 2026"
    assert items[0].url == "https://veriportali.tuik.gov.tr/tr/press/57972"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-14T10:00:00+03:00"
    assert items[0].summary == (
        "TÜİK, Tarım Ürünleri Üretici Fiyat Endeksi verisini "
        "Eylül 2026 dönemi için yayımladı."
    )
    assert items[0].metadata["external_id"] == "57972"
    assert items[0].metadata["period"] == "Eylül 2026"
    assert items[0].metadata["type_id"] == 1


def test_fetch_uses_one_lightweight_api_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = TuikPressReleaseCollector(
        client=client,
        api_url="https://veriportali.tuik.gov.tr/api/tr/press/latest",
        max_items=1,
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert len(items) == 1


def test_rejects_api_error_and_changed_schema() -> None:
    with pytest.raises(TuikPayloadError, match="API hata bildirdi"):
        TuikPressReleaseCollector.parse_payload(
            {"data": [], "isError": True, "message": "bakım"}
        )
    with pytest.raises(TuikPayloadError, match="typeId"):
        TuikPressReleaseCollector.parse_payload(
            {"data": [{"name": "Eksik kayıt"}], "isError": False, "message": "ok"}
        )


def test_rejects_non_press_or_external_url() -> None:
    payload = load_fixture()
    data = payload["data"]
    assert isinstance(data, list)
    first = data[0]
    assert isinstance(first, dict)
    first["url"] = "https://example.com/tr/press/57972"

    with pytest.raises(TuikPayloadError, match="zorunlu alan"):
        TuikPressReleaseCollector.parse_payload(payload)
