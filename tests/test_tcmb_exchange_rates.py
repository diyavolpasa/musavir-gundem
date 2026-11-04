from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.collectors.tcmb_exchange_rates import (
    TcmbExchangeRateCollector,
    TcmbExchangeRatePayloadError,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tcmb_today.xml"
ISTANBUL = ZoneInfo("Europe/Istanbul")


def load_fixture() -> bytes:
    return FIXTURE.read_bytes()


def test_parses_daily_rates_as_one_dashboard_item() -> None:
    item = TcmbExchangeRateCollector.parse_xml(
        load_fixture(),
        retrieved_at=datetime(2026, 10, 14, 13, 0, tzinfo=ISTANBUL),
    )

    assert item.title == "TCMB Gösterge Kurları — 13.10.2026"
    assert item.published_at is not None
    assert item.published_at.isoformat() == "2026-10-13T15:30:00+03:00"
    assert item.url == "https://www.tcmb.gov.tr/kurlar/202610/13102026.xml"
    assert item.summary == (
        "TCMB döviz kurları: USD 49.2794 alış / 49.3681 satış; "
        "EUR 57.4930 alış / 57.5966 satış; GBP 66.0801 alış / 66.4247 satış."
    )
    assert item.metadata["external_id"] == "2026/193"
    assert item.metadata["rates"]["JPY"]["unit"] == 100
    assert item.metadata["rates"]["USD"]["banknote_selling"] == "49.4422"


def test_fetch_uses_official_today_xml() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = TcmbExchangeRateCollector(
        client=client,
        xml_url="https://example.test/today.xml",
        max_stale_days=10_000,
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 1
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url == "https://example.test/today.xml"


def test_rejects_stale_feed() -> None:
    with pytest.raises(TcmbExchangeRatePayloadError, match="güncel değil"):
        TcmbExchangeRateCollector.parse_xml(
            load_fixture(),
            retrieved_at=datetime(2026, 10, 25, 16, 0, tzinfo=ISTANBUL),
            max_stale_days=10,
        )


def test_rejects_missing_major_currency() -> None:
    content = load_fixture().replace(b'CurrencyCode="EUR"', b'CurrencyCode="CHF"')

    with pytest.raises(TcmbExchangeRatePayloadError, match="EUR"):
        TcmbExchangeRateCollector.parse_xml(
            content,
            retrieved_at=datetime(2026, 10, 14, 13, 0, tzinfo=ISTANBUL),
        )


def test_rejects_changed_xml_schema() -> None:
    with pytest.raises(TcmbExchangeRatePayloadError, match="kök elemanı"):
        TcmbExchangeRateCollector.parse_xml(
            b"<Rates />",
            retrieved_at=datetime(2026, 10, 14, 13, 0, tzinfo=ISTANBUL),
        )
