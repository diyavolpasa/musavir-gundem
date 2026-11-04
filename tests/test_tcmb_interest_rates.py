from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.tcmb_interest_rates import (
    TcmbInterestRateCollector,
    TcmbInterestRatePayloadError,
)

FIXTURES = Path(__file__).parent / "fixtures"
ARCHIVE_URL = "https://www.tcmb.gov.tr/press"
REDISCOUNT_URL = "https://www.tcmb.gov.tr/rediscount"
DECISION_URL = (
    "https://www.tcmb.gov.tr/wps/wcm/connect/TR/TCMB+TR/"
    "Main+Menu/Duyurular/Basin/2026/DUY2026-38"
)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_selects_latest_policy_decision_from_archive() -> None:
    links = TcmbInterestRateCollector.parse_policy_archive(
        fixture("tcmb_press_2026.html"),
        base_url=f"{ARCHIVE_URL}/2026",
    )

    assert links == [
        DECISION_URL,
        DECISION_URL.replace("DUY2026-38", "DUY2026-28"),
    ]


def test_parses_policy_rate_corridor() -> None:
    item = TcmbInterestRateCollector.parse_policy_detail(
        fixture("tcmb_policy_decision.html"),
        page_url=DECISION_URL,
    )

    assert item.title == "TCMB Politika Faizi Kararı — 10.09.2026"
    assert item.published_at is not None
    assert item.published_at.isoformat() == "2026-09-10T14:00:00+03:00"
    assert item.summary == (
        "Politika faizi %37; gecelik borç verme %40; gecelik borçlanma %35,5."
    )
    assert item.metadata["external_id"] == "2026-38"
    assert item.metadata["policy_rate"] == "37"


def test_parses_latest_rediscount_and_advance_rates() -> None:
    item = TcmbInterestRateCollector.parse_rediscount_table(
        fixture("tcmb_rediscount_rates.html"),
        page_url=REDISCOUNT_URL,
    )

    assert item.title == "TCMB Reeskont ve Avans Faizleri — 20.12.2025"
    assert item.url == f"{REDISCOUNT_URL}#2025-12-20"
    assert item.summary == (
        "Reeskont işlemlerinde iskonto oranı %38,75; "
        "avans işlemlerinde faiz oranı %39,75."
    )
    assert item.metadata["rediscount_rate"] == "38,75"
    assert item.metadata["advance_rate"] == "39,75"


def test_fetch_requests_only_latest_decision_and_rate_table() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        url = str(request.url)
        if url == f"{ARCHIVE_URL}/2026":
            return httpx.Response(200, text=fixture("tcmb_press_2026.html"))
        if url == DECISION_URL:
            return httpx.Response(200, text=fixture("tcmb_policy_decision.html"))
        if url == REDISCOUNT_URL:
            return httpx.Response(200, text=fixture("tcmb_rediscount_rates.html"))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = TcmbInterestRateCollector(
        client=client,
        policy_archive_url=ARCHIVE_URL,
        rediscount_url=REDISCOUNT_URL,
        current_year=2026,
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert [str(request.url) for request in requests] == [
        f"{ARCHIVE_URL}/2026",
        DECISION_URL,
        REDISCOUNT_URL,
    ]


def test_rejects_changed_policy_page() -> None:
    with pytest.raises(TcmbInterestRatePayloadError, match="ayrıştırılamadı"):
        TcmbInterestRateCollector.parse_policy_detail(
            "<html><body>Yeni sayfa biçimi</body></html>",
            page_url=DECISION_URL,
        )


def test_rejects_changed_rediscount_table() -> None:
    with pytest.raises(TcmbInterestRatePayloadError, match="ayrıştırılamadı"):
        TcmbInterestRateCollector.parse_rediscount_table(
            "<html><body>Tablo bulunamadı</body></html>",
            page_url=REDISCOUNT_URL,
        )
