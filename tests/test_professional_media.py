from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.professional_media import (
    ProfessionalMediaCollector,
    ProfessionalMediaPayloadError,
)

FIXTURES = Path(__file__).parent / "fixtures"
TERMS = ("vergi", "kdv", "muhasebe", "sgk")


def _alomaliye() -> object:
    return json.loads((FIXTURES / "alomaliye_posts.json").read_text(encoding="utf-8"))


def _muhasebetr() -> bytes:
    return (FIXTURES / "muhasebetr_feed.xml").read_bytes()


def test_parses_and_filters_alomaliye_posts() -> None:
    items = ProfessionalMediaCollector.parse_alomaliye(
        _alomaliye(), included_terms=TERMS
    )

    assert len(items) == 1
    assert items[0].title == "SGK’dan Özel İnşaatlarda Asgari İşçilik Açıklaması"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-19T12:33:28+03:00"
    assert items[0].metadata["publisher"] == "Alomaliye"
    assert items[0].summary is not None and "asgari işçilik" in items[0].summary


def test_parses_and_filters_muhasebetr_feed() -> None:
    items = ProfessionalMediaCollector.parse_muhasebetr(
        _muhasebetr(),
        included_terms=TERMS,
        excluded_title_terms=("iş ilanı",),
    )

    assert len(items) == 1
    assert items[0].title == "İnşaat Sektöründe KDV İadesi ve Vergisel Kritik Noktalar"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-19T00:00:00+03:00"
    assert items[0].metadata["publisher"] == "MuhasebeTR"


def test_fetch_combines_feeds_and_sorts() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "www.alomaliye.com":
            return httpx.Response(200, json=_alomaliye())
        return httpx.Response(200, content=_muhasebetr())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = ProfessionalMediaCollector(
        client=client,
        included_terms=TERMS,
        excluded_title_terms=("iş ilanı",),
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert len(items) == 2
    assert items[0].metadata["publisher"] == "Alomaliye"


def test_rejects_changed_shapes_dates_and_unsafe_urls() -> None:
    with pytest.raises(ProfessionalMediaPayloadError, match="liste değil"):
        ProfessionalMediaCollector.parse_alomaliye({})
    with pytest.raises(ProfessionalMediaPayloadError, match="kök yapısı"):
        ProfessionalMediaCollector.parse_muhasebetr("<feed></feed>")

    bad_date = _alomaliye()
    assert isinstance(bad_date, list)
    bad_date[0]["date"] = "19 Ekim 2026"
    with pytest.raises(ProfessionalMediaPayloadError, match="ayrıştırılamadı"):
        ProfessionalMediaCollector.parse_alomaliye(bad_date)

    bad_url = _muhasebetr().replace(
        b"https://www.muhasebetr.com", b"https://example.com", 1
    )
    with pytest.raises(ProfessionalMediaPayloadError, match="güvenli olmayan"):
        ProfessionalMediaCollector.parse_muhasebetr(bad_url)


@pytest.mark.parametrize("as_bytes", [True, False])
def test_repairs_bare_ampersands_without_corrupting_entities_or_cdata(as_bytes: bool) -> None:
    content = '''<?xml version="1.0" encoding="iso-8859-9"?>
    <rss><channel><item><title>Vergi & Denetim &amp; Stok &#38; Sayım</title>
    <link>https://www.muhasebetr.com/yazi/?id=1&amp;tip=2</link>
    <pubDate>14.12.2026</pubDate><description><![CDATA[A & B]]></description>
    </item><item><title><![CDATA[Muhasebe & Vergi]]></title>
    <link>https://www.muhasebetr.com/yazi/2</link><pubDate>14.12.2026</pubDate>
    </item></channel></rss>'''
    items = ProfessionalMediaCollector.parse_muhasebetr(
        content.encode("iso-8859-9") if as_bytes else content
    )
    assert items[0].title == "Vergi & Denetim & Stok & Sayım"
    assert items[0].url.endswith("?id=1&tip=2")
    assert items[1].title == "Muhasebe & Vergi"
