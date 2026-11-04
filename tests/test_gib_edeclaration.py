from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_edeclaration import (
    GibEdeclarationCollector,
    GibEdeclarationPayloadError,
)

FIXTURE = Path(__file__).parent / "fixtures" / "gib_edeclaration.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_filters_system_and_program_update_announcements() -> None:
    items = GibEdeclarationCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "eQx79qAB_xjwdvFO6cd7"
    assert items[0].metadata["announcement_type"] == "sistem-uygulama"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-01T00:00:00+03:00"
    assert items[1].summary == (
        "Beyanname Düzenleme Programının güncellenmesi gerekmektedir."
    )


def test_excludes_filing_reminders_and_defter_beyan() -> None:
    items = GibEdeclarationCollector.parse_payload(load_fixture())
    titles = [item.title for item in items]

    assert all("BEYAN DÖNEMİ" not in title for title in titles)
    assert all("DEFTER-BEYAN" not in title for title in titles)


def test_fetch_uses_system_application_category() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibEdeclarationCollector(
        client=client, api_url="https://example.test/api"
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.params["size"] == "150"
    assert json.loads(requests[0].content) == {"type": 2, "ilkodu": "UNIVERSAL"}


def test_turkish_text_normalization_matches_system_terms() -> None:
    payload = load_fixture()
    entry = payload["resultContainer"]["content"][0]
    entry["title"] = "ELEKTRONİK BEYANNAME SİSTEMİ GÜNCELLENDİ"
    entry["description"] = ""
    entry["summary"] = ""

    assert len(GibEdeclarationCollector.parse_payload(payload)) == 2


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibEdeclarationPayloadError, match="resultContainer.content"):
        GibEdeclarationCollector.parse_payload(
            {"status": 200, "resultContainer": {}}
        )
