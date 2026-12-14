from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.google_news_signals import (
    GoogleNewsBusinessTopicCollector,
    GoogleNewsFeedError,
    GoogleNewsSignalsCollector,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _feed() -> bytes:
    return (FIXTURES / "google_news.xml").read_bytes()


def test_parses_news_as_explicit_signal_with_publisher() -> None:
    items = GoogleNewsSignalsCollector.parse_feed(
        _feed(), query_terms=("KDV tevkifatı", "GİB tebliğ")
    )

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-19T11:15:00+03:00"
    assert items[0].summary == "Google News sinyali · Örnek Gazete"
    assert items[0].metadata["is_news"] is True
    assert items[0].metadata["matched_terms"] == ["KDV tevkifatı"]
    assert items[1].metadata["publisher"] == "Vergi Haber"


def test_fetch_batches_queries_deduplicates_and_limits() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=_feed())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GoogleNewsSignalsCollector(
        client=client,
        queries=("KDV tevkifatı", "GİB tebliğ", "e-fatura zorunluluğu"),
        batch_size=2,
        max_items=1,
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert requests[0].url.params["hl"] == "tr"
    assert requests[0].url.params["gl"] == "TR"
    assert '"KDV tevkifatı" OR "GİB tebliğ"' == requests[0].url.params["q"]
    assert len(items) == 1
    assert items[0].metadata["external_id"] == "article-one"


def test_rejects_changed_shape_missing_fields_and_unsafe_links() -> None:
    with pytest.raises(GoogleNewsFeedError, match="kök yapısı"):
        GoogleNewsSignalsCollector.parse_feed("<feed></feed>")
    with pytest.raises(GoogleNewsFeedError, match="zorunlu alan"):
        GoogleNewsSignalsCollector.parse_feed(
            _feed().replace(b"<guid isPermaLink=\"false\">article-one</guid>", b"")
        )
    with pytest.raises(GoogleNewsFeedError, match="güvenli olmayan haber"):
        GoogleNewsSignalsCollector.parse_feed(
            _feed().replace(b"https://news.google.com", b"https://example.com", 1)
        )


def test_filters_body_only_matches_and_irrelevant_titles() -> None:
    body_only = _feed().replace(
        "KDV tevkifatı uygulamasında yeni düzenleme".encode(),
        "Gündemden son haberler".encode(),
    )
    items = GoogleNewsSignalsCollector.parse_feed(
        body_only,
        query_terms=("KDV tevkifatı", "GİB tebliğ"),
    )
    assert [item.metadata["external_id"] for item in items] == ["article-two"]

    excluded = GoogleNewsSignalsCollector.parse_feed(
        _feed(),
        query_terms=("KDV tevkifatı", "GİB tebliğ"),
        excluded_title_terms=("yeni düzenleme",),
    )
    assert [item.metadata["external_id"] for item in excluded] == ["article-two"]


def test_business_topic_fetches_single_unfiltered_feed() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=_feed())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = GoogleNewsBusinessTopicCollector(
        client=client,
        feed_url=(
            "https://news.google.com/rss/topics/"
            "CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FuUnlHZ0pVVWlnQVAB"
            "?hl=tr&gl=TR&ceid=TR%3Atr"
        ),
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].url.path.startswith("/rss/topics/")
    assert len(items) == 2
    assert items[0].metadata["document_type"] == "is_haberi"
    assert items[0].metadata["feed_name"] == "Google Haberler — İş"
    assert items[0].summary == "Google Haberler İş · Örnek Gazete"


def test_rate_limit_retries_once_and_spaces_query_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    monkeypatch.setattr("app.collectors.google_news_signals.time.sleep", delays.append)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, content=_feed())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = GoogleNewsSignalsCollector(
            client=client, queries=("KDV tevkifatı", "GİB tebliğ"), batch_size=1
        ).fetch()
    assert len(items) == 2
    assert len(requests) == 3
    assert delays == [3.0, 2.0]


@pytest.mark.parametrize("retry_after,expected_requests", [("120", 1), ("0", 2)])
def test_persistent_rate_limit_is_reported_without_unbounded_retry(
    monkeypatch: pytest.MonkeyPatch, retry_after: str, expected_requests: int
) -> None:
    monkeypatch.setattr("app.collectors.google_news_signals.time.sleep", lambda _: None)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": retry_after})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            GoogleNewsSignalsCollector(client=client, queries=("vergi",)).fetch()
    assert len(requests) == expected_requests
