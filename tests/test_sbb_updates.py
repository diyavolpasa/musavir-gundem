from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.sbb_updates import SbbFeedError, SbbUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "sbb_feed.xml"


def load_fixture() -> bytes:
    return FIXTURE.read_bytes()


def test_parses_official_feed_and_filters_personnel_noise() -> None:
    items = SbbUpdatesCollector.parse_feed(load_fixture())

    assert len(items) == 2
    assert items[0].title == "2027 Yılı İdare Bütçe Tekliflerinin Şekli"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-09T18:23:29+03:00"
    assert items[0].summary == (
        "2027 Yılı İdare Bütçe Tekliflerinin Şekli için tıklayınız."
    )
    assert items[0].metadata["external_id"] == "https://www.sbb.gov.tr/?p=12345"
    assert items[1].summary == "Türkiye ekonomisindeki haftalık gelişmeler yayımlandı."


def test_fetch_uses_one_rss_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SbbUpdatesCollector(
        client=client,
        feed_url="https://www.sbb.gov.tr/feed/",
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert len(items) == 2


def test_rejects_changed_feed_shape() -> None:
    with pytest.raises(SbbFeedError, match="kök yapısı"):
        SbbUpdatesCollector.parse_feed(b"<feed />")


def test_rejects_external_link() -> None:
    content = load_fixture().replace(
        b"https://www.sbb.gov.tr/2027-yili-idare-butce-tekliflerinin-sekli/",
        b"https://example.com/untrusted/",
    )
    with pytest.raises(SbbFeedError, match="güvenli olmayan"):
        SbbUpdatesCollector.parse_feed(content)
