from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.economy_press import EconomyPressCollector, EconomyPressFeedError

FIXTURES = Path(__file__).parent / "fixtures"


def _feed(*, domain: str = "www.dunya.com") -> bytes:
    content = (FIXTURES / "economy_press.xml").read_bytes()
    return content.replace(b"www.dunya.com", domain.encode())


def test_parses_only_relevant_domestic_economy_titles() -> None:
    items = EconomyPressCollector.parse_feed(
        _feed(),
        publisher="Dünya",
        source_endpoint="https://www.dunya.com/rss/ekonomi.xml",
        allowed_domain="dunya.com",
        included_terms=("tcmb", "politika faizi", "faiz kararı"),
        excluded_title_terms=("fed", "abd"),
    )

    assert len(items) == 1
    assert items[0].title == "TCMB politika faizini sabit tuttu"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-19T11:30:00+03:00"
    assert items[0].metadata["publisher"] == "Dünya"
    assert items[0].metadata["is_news"] is True


def test_fetch_combines_dunya_and_ekonomim() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "www.dunya.com":
            return httpx.Response(200, content=_feed())
        return httpx.Response(200, content=_feed(domain="www.ekonomim.com"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = EconomyPressCollector(
        client=client,
        included_terms=("tcmb", "politika faizi", "faiz kararı"),
        excluded_title_terms=("fed",),
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert len(items) == 2
    assert {item.metadata["publisher"] for item in items} == {"Dünya", "Ekonomim"}


def test_rejects_changed_shape_bad_date_and_unsafe_url() -> None:
    with pytest.raises(EconomyPressFeedError, match="kök yapısı"):
        EconomyPressCollector.parse_feed(
            "<feed></feed>",
            publisher="Dünya",
            source_endpoint="https://www.dunya.com/rss/ekonomi.xml",
            allowed_domain="dunya.com",
        )
    with pytest.raises(EconomyPressFeedError, match="ayrıştırılamadı"):
        EconomyPressCollector.parse_feed(
            _feed().replace(b"Mon, 19 Oct 2026 11:30:00 +0300", b"19 Ekim 2026"),
            publisher="Dünya",
            source_endpoint="https://www.dunya.com/rss/ekonomi.xml",
            allowed_domain="dunya.com",
        )
    with pytest.raises(EconomyPressFeedError, match="güvenli olmayan"):
        EconomyPressCollector.parse_feed(
            _feed().replace(b"https://www.dunya.com", b"https://example.com", 1),
            publisher="Dünya",
            source_endpoint="https://www.dunya.com/rss/ekonomi.xml",
            allowed_domain="dunya.com",
        )


def test_short_term_does_not_match_inside_another_word() -> None:
    items = EconomyPressCollector.parse_feed(
        _feed().replace(
            "Otomotiv sektöründe yeni model tanıtıldı".encode(),
            b"Ekonomi Koordinasyon Kurulu toplandi",
        ),
        publisher="Dünya",
        source_endpoint="https://www.dunya.com/rss/ekonomi.xml",
        allowed_domain="dunya.com",
        included_terms=("kur",),
    )
    assert items == []
