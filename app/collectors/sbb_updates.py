from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

SBB_FEED_URL = "https://www.sbb.gov.tr/feed/"
ISTANBUL = ZoneInfo("Europe/Istanbul")
DEFAULT_EXCLUDED_TITLE_TERMS = (
    "sınav",
    "personel",
    "yerleştirilen",
    "uzman yardımcılığı",
    "işe alım",
)


class SbbFeedError(ValueError):
    """Raised when SBB's official RSS feed no longer matches its schema."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return _clean_text(" ".join(self.parts))


class SbbUpdatesCollector(BaseCollector):
    code = "sbb"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feed_url: str = SBB_FEED_URL,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = DEFAULT_EXCLUDED_TITLE_TERMS,
    ) -> None:
        self._client = client
        self._feed_url = feed_url
        self._max_items = max(1, min(max_items, 50))
        self._excluded_title_terms = tuple(
            term.casefold() for term in excluded_title_terms if term.strip()
        )

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._feed_url)
            response.raise_for_status()
            return self.parse_feed(
                response.content,
                source_endpoint=str(response.url),
                max_items=self._max_items,
                excluded_title_terms=self._excluded_title_terms,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_feed(
        cls,
        content: bytes | str,
        *,
        source_endpoint: str = SBB_FEED_URL,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = DEFAULT_EXCLUDED_TITLE_TERMS,
    ) -> list[RawItem]:
        if isinstance(content, bytes):
            content = content.lstrip(b"\xef\xbb\xbf")
        else:
            content = content.lstrip("\ufeff")
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise SbbFeedError("SBB RSS akışı ayrıştırılamadı") from exc
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise SbbFeedError("SBB RSS kök yapısı değişti")

        excluded = tuple(term.casefold() for term in excluded_title_terms)
        items: list[RawItem] = []
        for entry in channel.findall("item"):
            title = _clean_text(entry.findtext("title"))
            if any(term in title.casefold() for term in excluded):
                continue
            items.append(cls._parse_entry(entry, source_endpoint=source_endpoint))
            if len(items) >= max(1, min(max_items, 50)):
                break
        return items

    @classmethod
    def _parse_entry(
        cls,
        entry: ElementTree.Element,
        *,
        source_endpoint: str,
    ) -> RawItem:
        title = _clean_text(entry.findtext("title"))
        url = _clean_text(entry.findtext("link"))
        date_value = _clean_text(entry.findtext("pubDate"))
        description = cls._html_to_text(entry.findtext("description"))
        guid = _clean_text(entry.findtext("guid"))
        if not title or not url or not date_value:
            raise SbbFeedError("SBB RSS kaydında zorunlu alan eksik")
        if not cls._is_safe_sbb_url(url):
            raise SbbFeedError("SBB RSS kaydı güvenli olmayan bağlantı içeriyor")
        try:
            published_at = parsedate_to_datetime(date_value)
        except (TypeError, ValueError) as exc:
            raise SbbFeedError(f"SBB RSS tarihi ayrıştırılamadı: {date_value}") from exc
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=ISTANBUL)
        else:
            published_at = published_at.astimezone(ISTANBUL)

        return RawItem(
            url=url,
            title=title,
            published_at=published_at,
            summary=cls._one_sentence(description),
            metadata={
                "external_id": guid or url,
                "feed_type": "official_rss",
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _html_to_text(value: Any) -> str:
        if not value:
            return ""
        parser = _HtmlTextExtractor()
        parser.feed(unescape(str(value)))
        return parser.text()

    @staticmethod
    def _one_sentence(value: str, limit: int = 220) -> str | None:
        if not value:
            return None
        sentence = re.split(r"(?<=[.!?])\s+", value, maxsplit=1)[0]
        if len(sentence) <= limit:
            return sentence
        shortened = sentence[: limit - 1].rsplit(" ", 1)[0]
        return f"{shortened}…"

    @staticmethod
    def _is_safe_sbb_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "sbb.gov.tr" or hostname.endswith(".sbb.gov.tr")
        )


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
