from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.masak_updates import MasakPayloadError, MasakUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "masak_posts.json"


def load_fixture() -> list[dict[str, object]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_updates_and_classifies_document_type() -> None:
    items = MasakUpdatesCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-12T09:06:58+03:00"
    assert items[0].metadata["document_type"] == "rehber"
    assert items[1].metadata["document_type"] == "teblig"
    assert items[0].url == (
        "https://masak.hmb.gov.tr/duyuru/"
        "kiralik-hesaplarla-mucadele-supheli-islem-bildirimi-rehberi-yayimlandi"
    )
    assert items[0].summary == (
        "Malî Suçları Araştırma Kurulu tarafından yeni rehber hazırlanmıştır."
    )


def test_fetch_requests_only_official_announcements_category() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = MasakUpdatesCollector(client=client).fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 1
    assert requests[0].url.params["category_name"] == "duyurular"
    assert requests[0].url.params["per_page"] == "25"


def test_rejects_changed_payload_shape() -> None:
    with pytest.raises(MasakPayloadError, match="kayıt listesi"):
        MasakUpdatesCollector.parse_payload({"items": []})

    broken = load_fixture()
    del broken[0]["title"]
    with pytest.raises(MasakPayloadError, match="zorunlu alan"):
        MasakUpdatesCollector.parse_payload(broken)
