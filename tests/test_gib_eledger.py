from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_eledger import GibEledgerCollector, GibEledgerPayloadError

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_filters_and_parses_current_eledger_announcements() -> None:
    items = GibEledgerCollector.parse_payload(
        load_fixture("gib_eledger_current.json"), announcement_type=0
    )

    assert len(items) == 1
    assert items[0].metadata["external_id"] == "18142"
    assert items[0].metadata["announcement_type"] == "guncel"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-06-08T17:49:35+03:00"
    assert items[0].url.endswith("/18142_elektronik_defter_suresi_uzatildi")
    assert items[0].summary == (
        "Elektronik defter ve berat dosyalarının yüklenme süresi uzatılmıştır."
    )


def test_filters_and_parses_system_eledger_announcements() -> None:
    items = GibEledgerCollector.parse_payload(
        load_fixture("gib_eledger_system.json"), announcement_type=2
    )

    assert len(items) == 1
    assert items[0].metadata["external_id"] == "sPuB25sBcbBXlkCvcV7J"
    assert items[0].metadata["announcement_type"] == "sistem-uygulama"
    assert items[0].url.startswith("https://dijital.gib.gov.tr/duyurular")


def test_fetch_merges_two_official_categories() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        announcement_type = json.loads(request.content)["type"]
        fixture_name = (
            "gib_eledger_current.json"
            if announcement_type == 0
            else "gib_eledger_system.json"
        )
        return httpx.Response(200, json=load_fixture(fixture_name))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibEledgerCollector(client=client, api_url="https://example.test/api")
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 2
    assert [json.loads(request.content)["type"] for request in requests] == [0, 2]
    assert all(request.url.params["size"] == "200" for request in requests)


def test_does_not_match_defterdarlik_or_defter_beyan() -> None:
    current_items = GibEledgerCollector.parse_payload(
        load_fixture("gib_eledger_current.json"), announcement_type=0
    )
    system_items = GibEledgerCollector.parse_payload(
        load_fixture("gib_eledger_system.json"), announcement_type=2
    )

    assert all("Defterdarlığı" not in item.title for item in current_items)
    assert all("DEFTER-BEYAN" not in item.title for item in system_items)


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibEledgerPayloadError, match="resultContainer.content"):
        GibEledgerCollector.parse_payload(
            {"status": 200, "resultContainer": {}}, announcement_type=0
        )
