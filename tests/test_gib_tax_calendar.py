from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.collectors.gib_tax_calendar import (
    GibTaxCalendarCollector,
    GibTaxCalendarPayloadError,
)

FIXTURE = Path(__file__).parent / "fixtures" / "gib_tax_calendar.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_official_tax_calendar_shape() -> None:
    items = GibTaxCalendarCollector.parse_payload(load_fixture())

    assert len(items) == 2
    assert items[0].metadata["external_id"] == "7947"
    assert items[0].metadata["deadline"] == "2026-10-14"
    assert items[0].metadata["subject"] == "Berat"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-14T00:00:00+03:00"
    assert items[0].url == (
        "https://gib.gov.tr/vergi-takvimi?selectedDate=2026-10-14#yukumluluk-7947"
    )


def test_fetch_requests_only_upcoming_window() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibTaxCalendarCollector(
        client=client,
        api_url="https://example.test/calendar",
        window_days=45,
        today_provider=lambda: date(2026, 10, 14),
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.params["sortFieldName"] == "stopdate"
    body = json.loads(request.content)
    filters = body["searchRequestListDTOS"]
    assert filters[0]["value"] == "2026-10-13T23:59:59"
    assert filters[0]["operation"] == "GREATER_THAN"
    assert filters[1]["value"] == "2026-11-29T00:00:00"
    assert filters[1]["operation"] == "LESS_THAN"


def test_fetch_can_request_the_whole_financial_year() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GibTaxCalendarCollector(
        client=client,
        api_url="https://example.test/calendar",
        whole_year=True,
        page_size=1000,
        today_provider=lambda: date(2026, 10, 20),
    )
    collector.fetch()
    client.close()

    request = requests[0]
    assert request.url.params["size"] == "1000"
    filters = json.loads(request.content)["searchRequestListDTOS"]
    assert filters[0]["value"] == "2025-12-31T23:59:59"
    assert filters[1]["value"] == "2027-01-01T00:00:00"


def test_rejects_changed_api_schema() -> None:
    with pytest.raises(GibTaxCalendarPayloadError, match="resultContainer listesi"):
        GibTaxCalendarCollector.parse_payload({"status": 200, "resultContainer": {}})
