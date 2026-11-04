from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_announcements import GibAnnouncementsCollector, GibPayloadError

FIXTURE = Path(__file__).parent / "fixtures" / "gib_announcements.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_api_shape() -> None:
    items = GibAnnouncementsCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "19152"
    assert items[0].title.startswith("Vergi Usul Kanunu")
    assert items[0].summary == (
        "Vergi Usul Kanunu Genel Tebliği (Sıra No: 596) 11/10/2026 tarihli ve "
        "33397 sayılı Resmi Gazete’de yayımlandı."
    )
    assert items[0].published_at is not None
    assert items[0].published_at.utcoffset().total_seconds() == 3 * 60 * 60
    assert items[0].url.endswith("resmi_gazetede_yayimlandi")


def test_fetch_uses_verified_gib_request_contract() -> None:
    payload = load_fixture()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.params["page"] == "0"
        assert request.url.params["sortFieldName"] == "startdate"
        assert json.loads(request.content) == {"type": 0, "ilkodu": "UNIVERSAL"}
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibAnnouncementsCollector(client=client, api_url="https://example.test/api")
    assert len(collector.fetch()) == 2
    client.close()


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibPayloadError, match="resultContainer.content"):
        GibAnnouncementsCollector.parse_payload({"status": 200, "resultContainer": {}})

