from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.development_agency_supports import (
    DevelopmentAgencyPayloadError,
    DevelopmentAgencySupportsCollector,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _html() -> str:
    return (FIXTURES / "kalkinma_destekleri.html").read_text(encoding="utf-8")


def test_parses_program_agency_and_application_dates() -> None:
    items = DevelopmentAgencySupportsCollector.parse_html(_html())

    assert len(items) == 2
    assert items[0].title == "Dijital Dönüşüm Destek Programı"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-04-15T00:00:00+03:00"
    assert items[0].metadata["agency"] == "Ankara Kalkınma Ajansı"
    assert items[0].metadata["application_end"] == "2026-05-30"
    assert items[1].summary is not None and "29.03.2026" in items[1].summary


def test_fetch_uses_non_www_official_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://ka.gov.tr/destekler"
        return httpx.Response(200, text=_html())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = DevelopmentAgencySupportsCollector(client=client).fetch()
    client.close()
    assert len(items) == 2


def test_rejects_missing_cards_bad_dates_and_unsafe_urls() -> None:
    with pytest.raises(DevelopmentAgencyPayloadError, match="kartı bulunamadı"):
        DevelopmentAgencySupportsCollector.parse_html("<html></html>")
    with pytest.raises(DevelopmentAgencyPayloadError, match="ayrıştırılamadı"):
        DevelopmentAgencySupportsCollector.parse_html(
            _html().replace("15 Nisan 2026", "yakında")
        )
    with pytest.raises(DevelopmentAgencyPayloadError, match="güvenli olmayan"):
        DevelopmentAgencySupportsCollector.parse_html(
            _html().replace("https://api.ka.gov.tr", "https://example.com", 1)
        )
