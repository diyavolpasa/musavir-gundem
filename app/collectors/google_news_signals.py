from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
GOOGLE_NEWS_BUSINESS_TOPIC_URL = (
    "https://news.google.com/topics/"
    "CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FuUnlHZ0pVVWlnQVAB"
    "?hl=tr&gl=TR&ceid=TR%3Atr"
)
GOOGLE_NEWS_BUSINESS_RSS_URL = (
    "https://news.google.com/rss/topics/"
    "CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FuUnlHZ0pVVWlnQVAB"
    "?hl=tr&gl=TR&ceid=TR%3Atr"
)
ISTANBUL = ZoneInfo("Europe/Istanbul")


class GoogleNewsFeedError(ValueError):
    """Raised when Google News RSS is unavailable or changes shape."""


class GoogleNewsSignalsCollector(BaseCollector):
    code = "gnews"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feed_url: str = GOOGLE_NEWS_RSS_URL,
        queries: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
        batch_size: int = 6,
        max_items: int = 60,
    ) -> None:
        self._client = client
        self._feed_url = feed_url
        self._queries = tuple(query.strip() for query in queries if query.strip())
        self._excluded_title_terms = tuple(
            _normalize_tr(term) for term in excluded_title_terms if term.strip()
        )
        self._batch_size = max(1, min(batch_size, 10))
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        self._validate_feed_url(self._feed_url)
        if not self._queries:
            raise GoogleNewsFeedError("Google News için en az bir arama sorgusu gerekli")
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        items: list[RawItem] = []
        try:
            for index, batch in enumerate(_batches(self._queries, self._batch_size)):
                if index:
                    time.sleep(2.0)
                search_query = " OR ".join(f'"{query}"' for query in batch)
                response = _get_feed(
                    client,
                    self._feed_url,
                    params={
                        "q": search_query,
                        "hl": "tr",
                        "gl": "TR",
                        "ceid": "TR:tr",
                    },
                )
                response.raise_for_status()
                items.extend(
                    self.parse_feed(
                        response.content,
                        source_endpoint=str(response.url),
                        query_terms=batch,
                        excluded_title_terms=self._excluded_title_terms,
                    )
                )
        finally:
            if owns_client:
                client.close()

        return sorted(
            {item.metadata["external_id"]: item for item in items}.values(),
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )[: self._max_items]

    @classmethod
    def parse_feed(
        cls,
        content: bytes | str,
        *,
        source_endpoint: str = GOOGLE_NEWS_RSS_URL,
        query_terms: Sequence[str] = (),
        excluded_title_terms: Sequence[str] = (),
        feed_name: str = "Google News Vergi ve Muhasebe",
        document_type: str = "haber_sinyali",
        summary_label: str = "Google News sinyali",
    ) -> list[RawItem]:
        if isinstance(content, bytes):
            content = content.lstrip(b"\xef\xbb\xbf")
        else:
            content = content.lstrip("\ufeff")
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise GoogleNewsFeedError("Google News RSS akışı ayrıştırılamadı") from exc
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise GoogleNewsFeedError("Google News RSS kök yapısı değişti")

        items: list[RawItem] = []
        exclusions = tuple(_normalize_tr(term) for term in excluded_title_terms)
        for entry in channel.findall("item"):
            title = _clean_text(entry.findtext("title"))
            url = _clean_text(entry.findtext("link"))
            guid = _clean_text(entry.findtext("guid"))
            date_value = _clean_text(entry.findtext("pubDate"))
            source = entry.find("source")
            publisher = _clean_text(source.text if source is not None else "")
            publisher_url = _clean_text(source.get("url") if source is not None else "")
            if not all((title, url, guid, date_value, publisher)):
                raise GoogleNewsFeedError("Google News RSS kaydında zorunlu alan eksik")
            normalized_title = _normalize_tr(title)
            matched_terms = _matched_terms(title, query_terms)
            if query_terms and not matched_terms:
                continue
            if any(term in normalized_title for term in exclusions):
                continue
            cls._validate_item_url(url)
            try:
                published_at = parsedate_to_datetime(date_value)
            except (TypeError, ValueError) as exc:
                raise GoogleNewsFeedError(
                    f"Google News RSS tarihi ayrıştırılamadı: {date_value}"
                ) from exc
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=ISTANBUL)
            else:
                published_at = published_at.astimezone(ISTANBUL)

            items.append(
                RawItem(
                    url=url,
                    title=title,
                    published_at=published_at,
                    summary=f"{summary_label} · {publisher}",
                    metadata={
                        "external_id": guid,
                        "document_type": document_type,
                        "feed_name": feed_name,
                        "is_news": True,
                        "publisher": publisher,
                        "publisher_url": publisher_url,
                        "matched_terms": matched_terms,
                        "query_batch": list(query_terms),
                        "source_endpoint": source_endpoint,
                    },
                )
            )
        return items

    @staticmethod
    def _validate_feed_url(value: str) -> None:
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname != "news.google.com":
            raise GoogleNewsFeedError("Google News güvenli olmayan akış adresi içeriyor")

    @staticmethod
    def _validate_item_url(value: str) -> None:
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname != "news.google.com":
            raise GoogleNewsFeedError("Google News güvenli olmayan haber bağlantısı içeriyor")


class GoogleNewsBusinessTopicCollector(BaseCollector):
    """Collect Google's Turkish Business topic without mixing it into daily news."""

    code = "gnews_is"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feed_url: str = GOOGLE_NEWS_BUSINESS_RSS_URL,
        max_items: int = 100,
    ) -> None:
        self._client = client
        self._feed_url = feed_url
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        GoogleNewsSignalsCollector._validate_feed_url(self._feed_url)
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={"User-Agent": "MaliGundem/0.14 (+personal-feed-reader)"},
        )
        try:
            response = _get_feed(client, self._feed_url)
            response.raise_for_status()
            items = GoogleNewsSignalsCollector.parse_feed(
                response.content,
                source_endpoint=str(response.url),
                feed_name="Google Haberler — İş",
                document_type="is_haberi",
                summary_label="Google Haberler İş",
            )
        finally:
            if owns_client:
                client.close()
        return sorted(
            items,
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )[: self._max_items]


def _get_feed(client: httpx.Client, url: str, **kwargs: object) -> httpx.Response:
    response = client.get(url, **kwargs)
    if response.status_code != 429:
        return response
    # A single bounded retry; never hammer a rate-limited feed or ignore a
    # server's longer cooldown. The normal source health alert remains active
    # if collection still cannot complete.
    retry_after = response.headers.get("Retry-After", "5")
    try:
        delay = float(retry_after)
    except ValueError:
        try:
            retry_date = parsedate_to_datetime(retry_after)
            delay = (retry_date - datetime.now(retry_date.tzinfo)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            delay = 5.0
    if 0 <= delay <= 30:
        time.sleep(max(2.0, delay))
        return client.get(url, **kwargs)
    return response


def _batches(values: Sequence[str], size: int) -> list[tuple[str, ...]]:
    return [tuple(values[index : index + size]) for index in range(0, len(values), size)]


def _matched_terms(title: str, query_terms: Sequence[str]) -> list[str]:
    normalized_title = _normalize_tr(title)
    return [term for term in query_terms if _normalize_tr(term) in normalized_title]


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower().strip()
