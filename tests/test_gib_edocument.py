from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_edocument import GibEdocumentCollector, GibEdocumentPayloadError

FIXTURE = Path(__file__).parent / "fixtures" / "gib_edocument.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_filters_and_parses_edocument_announcements() -> None:
    items = GibEdocumentCollector.parse_payload(load_fixture())

    assert len(items) == 1
    assert items[0].metadata["external_id"] == "6qB1D6ABpioSrseYqRbW"
    assert items[0].metadata["announcement_type"] == "sistem-uygulama"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-08-17T00:00:00+03:00"
    assert items[0].url.startswith("https://dijital.gib.gov.tr/duyurular")
    assert items[0].summary == (
        "Taksi Mali Cihazlardan düzenlenecek fiş, e-Belge ve raporların "
        "formatını belirleyen teknik kılavuz yayımlanmıştır."
    )


def test_fetch_uses_system_application_category() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibEdocumentCollector(client=client, api_url="https://example.test/api")
    items = collector.fetch()
    client.close()

    assert len(items) == 1
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.params["size"] == "100"
    assert json.loads(requests[0].content) == {"type": 2, "ilkodu": "UNIVERSAL"}


def test_turkish_text_normalization_matches_edocument_terms() -> None:
    payload = load_fixture()
    entry = payload["resultContainer"]["content"][0]
    entry["title"] = "E-İRSALİYE UYGULAMA KILAVUZU GÜNCELLENDİ"
    entry["description"] = ""
    entry["summary"] = ""

    assert len(GibEdocumentCollector.parse_payload(payload)) == 1


def test_does_not_match_the_end_of_ve_belgeler_phrase() -> None:
    payload = load_fixture()
    entry = payload["resultContainer"]["content"][0]
    entry["title"] = "İade Taleplerine İlişkin Duyuru"
    entry["description"] = "Bilgi ve belgelerin internet üzerinden gönderilmesi gerekir."
    entry["summary"] = ""

    assert GibEdocumentCollector.parse_payload(payload) == []


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibEdocumentPayloadError, match="resultContainer.content"):
        GibEdocumentCollector.parse_payload({"status": 200, "resultContainer": {}})
