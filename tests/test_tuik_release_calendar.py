from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.collectors.tuik_release_calendar import (
    TuikCalendarPayloadError,
    TuikReleaseCalendarCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tuik_release_calendar.json"
ISTANBUL = ZoneInfo("Europe/Istanbul")
NOW = datetime(2026, 10, 14, 14, 0, tzinfo=ISTANBUL)


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_only_upcoming_tuik_events_inside_horizon() -> None:
    items = TuikReleaseCalendarCollector.parse_payload(
        load_fixture(), now=NOW, horizon_days=90
    )

    assert len(items) == 1
    assert items[0].title == "Takvim: Ücretli Çalışan İstatistikleri — Ağustos 2026"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-15T10:00:00+03:00"
    assert items[0].summary == (
        "TÜİK, Ücretli Çalışan İstatistikleri bültenini 15.10.2026 "
        "tarihinde saat 10:00'te yayımlamayı planlıyor."
    )
    assert items[0].url.startswith(
        "https://www.tuik.gov.tr/Kurumsal/Veri_Takvimi?yil=2026&kayit="
    )
    assert items[0].metadata["calendar_status"] == "upcoming"
    assert items[0].metadata["unit"] == "İŞGÜCÜ GİRDİ GÖSTERGELERİ GRUP BAŞKANLIĞI"


def test_fetch_makes_one_request_for_current_year() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = TuikReleaseCalendarCollector(
        client=client,
        api_url_template="https://www.tuik.gov.tr/calendar?year={year}",
        now_provider=lambda: NOW,
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].url == "https://www.tuik.gov.tr/calendar?year=2026"
    assert len(items) == 1


def test_rejects_changed_calendar_shape() -> None:
    with pytest.raises(TuikCalendarPayloadError, match="takvim listeleri"):
        TuikReleaseCalendarCollector.parse_payload({"items": []}, now=NOW)


def test_rejects_invalid_tuik_event_date() -> None:
    payload = load_fixture()
    upcoming = payload["yayindaOlmayanlarList"]
    assert isinstance(upcoming, list)
    first = upcoming[0]
    assert isinstance(first, dict)
    first["gTarih"] = "yarın"

    with pytest.raises(TuikCalendarPayloadError, match="tarihi ayrıştırılamadı"):
        TuikReleaseCalendarCollector.parse_payload(payload, now=NOW)
