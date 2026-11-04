from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_legislation import (
    GibLegislationCollector,
    GibLegislationPayloadError,
)

FIXTURE = Path(__file__).parent / "fixtures" / "gib_legislation.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_latest_legislation_api_shape() -> None:
    items = GibLegislationCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "11884"
    assert items[0].metadata["legislation_type"] == "TEBLIG"
    assert items[0].title == "596 SIRA NOLU VERGİ USUL KANUNU GENEL TEBLİĞİ"
    assert items[0].summary == "213 sayılı VERGİ USUL KANUNU · Resmî Gazete: 33397"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-11T00:00:00+03:00"
    assert items[1].metadata["legislation_type"] == "OZELGE"


def test_fetch_uses_single_verified_get_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibLegislationCollector(client=client, api_url="https://example.test/latest")
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url == "https://example.test/latest"


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibLegislationPayloadError, match="resultContainer.results"):
        GibLegislationCollector.parse_payload({"status": 200, "resultContainer": {}})


def test_rejects_non_gib_item_url() -> None:
    payload = load_fixture()
    payload["resultContainer"]["results"][0]["url"] = "https://example.test/item"

    with pytest.raises(GibLegislationPayloadError, match="beklenmeyen bağlantı"):
        GibLegislationCollector.parse_payload(payload)
