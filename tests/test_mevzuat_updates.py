from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.collectors.mevzuat_updates import MevzuatPayloadError, MevzuatUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "mevzuat_updates.json"
ISTANBUL = ZoneInfo("Europe/Istanbul")


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_latest_laws_from_official_service() -> None:
    items = MevzuatUpdatesCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-08-18T00:00:00+03:00"
    assert items[0].metadata["external_id"] == "1.5.7595"
    assert items[0].metadata["official_gazette_number"] == "33344"
    assert items[0].summary == "Kanun · Resmî Gazete 18.08.2026 / 33344 · Kabul 10.08.2026"
    assert items[0].url == (
        "https://www.mevzuat.gov.tr/"
        "mevzuat?MevzuatNo=7595&MevzuatTur=1&MevzuatTertip=5"
    )


def test_fetch_establishes_session_and_limits_query_to_current_year() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                text='<html><input name="antiforgerytoken" value="test-token"></html>',
                headers={"set-cookie": "session=test-session"},
            )
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = MevzuatUpdatesCollector(client=client, max_items=10).fetch()
    client.close()

    assert len(items) == 2
    assert [request.method for request in requests] == ["GET", "POST"]
    payload = json.loads(requests[1].content)
    current_year = str(datetime.now(ISTANBUL).year)
    assert payload["length"] == 10
    assert payload["parameters"]["MevzuatTur"] == "1"
    assert payload["parameters"]["BaslangicTarihi"] == current_year
    assert payload["parameters"]["BitisTarihi"] == current_year
    assert payload["parameters"]["antiforgerytoken"] == "test-token"
    assert requests[1].headers["x-requested-with"] == "XMLHttpRequest"


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(MevzuatPayloadError, match="kayıt listesini"):
        MevzuatUpdatesCollector.parse_payload({"items": []})

    broken_date = load_fixture()
    broken_date["data"][0]["resmiGazeteTarihi"] = "2026-08-18"
    with pytest.raises(MevzuatPayloadError, match="ayrıştırılamadı"):
        MevzuatUpdatesCollector.parse_payload(broken_date)

    unsafe = load_fixture()
    unsafe["data"][0]["url"] = "https://example.com/untrusted"
    with pytest.raises(MevzuatPayloadError, match="güvenli olmayan"):
        MevzuatUpdatesCollector.parse_payload(unsafe)
