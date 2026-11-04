from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

DUNYA_FEED_URL = "https://www.dunya.com/rss/ekonomi.xml"
EKONOMIM_FEED_URL = "https://www.ekonomim.com/rss/ekonomi.xml"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class EconomyPressFeedError(ValueError):
    """Raised when an economy press RSS feed changes or becomes unsafe."""


class EconomyPressCollector(BaseCollector):
    code = "ekonomi_basin"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feeds: tuple[tuple[str, str], ...] = (
            ("Dünya", DUNYA_FEED_URL),
            ("Ekonomim", EKONOMIM_FEED_URL),
        ),
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
        max_items: int = 40,
    ) -> None:
        self._client = client
        self._feeds = feeds
        self._included_terms = _normalized_terms(included_terms)
        self._excluded_title_terms = _normalized_terms(excluded_title_terms)
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        items: list[RawItem] = []
        try:
            for publisher, feed_url in self._feeds:
                domain = self._publisher_domain(publisher)
                self._validate_url(feed_url, domain)
                response = client.get(feed_url)
                response.raise_for_status()
                items.extend(
                    self.parse_feed(
                        response.content,
                        publisher=publisher,
                        source_endpoint=str(response.url),
                        allowed_domain=domain,
                        included_terms=self._included_terms,
                        excluded_title_terms=self._excluded_title_terms,
                    )
                )
        finally:
            if owns_client:
                client.close()

        return sorted(
            {item.url: item for item in items}.values(),
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )[: self._max_items]

    @classmethod
    def parse_feed(
        cls,
        content: bytes | str,
        *,
        publisher: str,
        source_endpoint: str,
        allowed_domain: str,
        included_terms: Sequence[str] = (),
        excluded_title_terms: Sequence[str] = (),
    ) -> list[RawItem]:
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise EconomyPressFeedError(f"{publisher} RSS akışı ayrıştırılamadı") from exc
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise EconomyPressFeedError(f"{publisher} RSS kök yapısı değişti")

        required = _normalized_terms(included_terms)
        exclusions = _normalized_terms(excluded_title_terms)
        items: list[RawItem] = []
        for entry in channel.findall("item"):
            title = _clean_text(entry.findtext("title"))
            url = _clean_text(entry.findtext("link"))
            guid = _clean_text(entry.findtext("guid"))
            date_value = _clean_text(entry.findtext("pubDate"))
            if not all((title, url, date_value)):
                raise EconomyPressFeedError(f"{publisher} RSS kaydında zorunlu alan eksik")
            cls._validate_url(url, allowed_domain)
            normalized_title = _normalize_tr(title)
            if any(term in normalized_title for term in exclusions):
                continue
            matches = [term for term in required if _contains_term(normalized_title, term)]
            if required and not matches:
                continue
            try:
                published_at = parsedate_to_datetime(date_value)
            except (TypeError, ValueError) as exc:
                raise EconomyPressFeedError(
                    f"{publisher} RSS tarihi ayrıştırılamadı: {date_value}"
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
                    summary=f"Ekonomi basını sinyali · {publisher}",
                    metadata={
                        "external_id": f"{_normalize_tr(publisher)}:{guid or url}",
                        "document_type": "ekonomi_haberi",
                        "feed_name": f"{publisher} Ekonomi",
                        "is_news": True,
                        "publisher": publisher,
                        "matched_terms": matches,
                        "source_endpoint": source_endpoint,
                    },
                )
            )
        return items

    @staticmethod
    def _publisher_domain(publisher: str) -> str:
        domains = {"Dünya": "dunya.com", "Ekonomim": "ekonomim.com"}
        try:
            return domains[publisher]
        except KeyError as exc:
            raise EconomyPressFeedError(f"Desteklenmeyen ekonomi yayını: {publisher}") from exc

    @staticmethod
    def _validate_url(value: str, domain: str) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (
            hostname == domain or hostname.endswith(f".{domain}")
        ):
            raise EconomyPressFeedError("Ekonomi basını güvenli olmayan bağlantı döndürdü")


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower().strip()


def _normalized_terms(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_normalize_tr(value) for value in values if value.strip())


def _contains_term(text: str, term: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text) is not None
