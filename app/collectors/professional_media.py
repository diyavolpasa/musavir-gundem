from __future__ import annotations

import html as html_module
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlparse
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

ALOMALIYE_API_URL = "https://www.alomaliye.com/wp-json/wp/v2/posts"
MUHASEBETR_FEED_URL = "https://www.muhasebetr.com/rss/"
ISTANBUL = ZoneInfo("Europe/Istanbul")
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 Chrome/141 Safari/537.36"
)


class ProfessionalMediaPayloadError(ValueError):
    """Raised when one of the selected professional media feeds changes shape."""


class ProfessionalMediaCollector(BaseCollector):
    code = "meslek_medya"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        alomaliye_api_url: str = ALOMALIYE_API_URL,
        muhasebetr_feed_url: str = MUHASEBETR_FEED_URL,
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
        items_per_feed: int = 30,
        max_items: int = 50,
    ) -> None:
        self._client = client
        self._alomaliye_api_url = alomaliye_api_url
        self._muhasebetr_feed_url = muhasebetr_feed_url
        self._included_terms = _normalized_terms(included_terms)
        self._excluded_title_terms = _normalized_terms(excluded_title_terms)
        self._items_per_feed = max(1, min(items_per_feed, 50))
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        self._validate_url(self._alomaliye_api_url, "alomaliye.com")
        self._validate_url(self._muhasebetr_feed_url, "muhasebetr.com")
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={"User-Agent": BROWSER_USER_AGENT},
        )
        try:
            alomaliye = client.get(
                self._alomaliye_api_url,
                params={"per_page": self._items_per_feed, "page": 1},
            )
            if alomaliye.status_code == 403:
                client.get("https://www.alomaliye.com/").raise_for_status()
                alomaliye = client.get(
                    self._alomaliye_api_url,
                    params={"per_page": self._items_per_feed, "page": 1},
                )
            alomaliye.raise_for_status()
            items = self.parse_alomaliye(
                alomaliye.json(),
                source_endpoint=str(alomaliye.url),
                included_terms=self._included_terms,
                excluded_title_terms=self._excluded_title_terms,
            )

            muhasebetr = client.get(self._muhasebetr_feed_url)
            muhasebetr.raise_for_status()
            items.extend(
                self.parse_muhasebetr(
                    muhasebetr.content,
                    source_endpoint=str(muhasebetr.url),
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
    def parse_alomaliye(
        cls,
        payload: object,
        *,
        source_endpoint: str = ALOMALIYE_API_URL,
        included_terms: Sequence[str] = (),
        excluded_title_terms: Sequence[str] = (),
    ) -> list[RawItem]:
        if not isinstance(payload, list):
            raise ProfessionalMediaPayloadError("Alomaliye yazı yanıtı liste değil")
        required = _normalized_terms(included_terms)
        exclusions = _normalized_terms(excluded_title_terms)
        items: list[RawItem] = []
        for row in payload:
            if not isinstance(row, Mapping):
                raise ProfessionalMediaPayloadError("Alomaliye yazı kaydı nesne değil")
            external_id = _clean_text(row.get("id"))
            date_value = _clean_text(row.get("date"))
            url = _clean_text(row.get("link"))
            title = cls._rendered_text(row.get("title"))
            excerpt = cls._rendered_text(row.get("excerpt"))
            if not all((external_id, date_value, url, title)):
                raise ProfessionalMediaPayloadError("Alomaliye kaydında zorunlu alan eksik")
            cls._validate_url(url, "alomaliye.com")
            normalized_title = _normalize_tr(title)
            if any(term in normalized_title for term in exclusions):
                continue
            normalized_content = _normalize_tr(f"{title} {excerpt}")
            matches = [term for term in required if term in normalized_content]
            if required and not matches:
                continue
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    published_at=cls._parse_iso_date(date_value, "Alomaliye"),
                    summary=cls._summary("Alomaliye", excerpt),
                    metadata={
                        "external_id": f"alomaliye:{external_id}",
                        "document_type": "meslek_haberi",
                        "feed_name": "Alomaliye",
                        "is_news": True,
                        "publisher": "Alomaliye",
                        "matched_terms": matches,
                        "source_endpoint": source_endpoint,
                    },
                )
            )
        return items

    @classmethod
    def parse_muhasebetr(
        cls,
        content: bytes | str,
        *,
        source_endpoint: str = MUHASEBETR_FEED_URL,
        included_terms: Sequence[str] = (),
        excluded_title_terms: Sequence[str] = (),
    ) -> list[RawItem]:
        # Some publisher titles contain an unescaped '&'. Repair text outside
        # CDATA only, preserving both the declared byte encoding and CDATA text.
        if isinstance(content, bytes):
            parts = re.split(rb"(<!\[CDATA\[.*?\]\]>)", content, flags=re.DOTALL)
            content = b"".join(
                part if index % 2 else re.sub(
                    rb"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)",
                    b"&amp;", part,
                )
                for index, part in enumerate(parts)
            )
        else:
            parts = re.split(r"(<!\[CDATA\[.*?\]\]>)", content, flags=re.DOTALL)
            content = "".join(
                part if index % 2 else re.sub(
                    r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)",
                    "&amp;", part,
                )
                for index, part in enumerate(parts)
            )
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise ProfessionalMediaPayloadError("MuhasebeTR RSS akışı ayrıştırılamadı") from exc
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise ProfessionalMediaPayloadError("MuhasebeTR RSS kök yapısı değişti")
        required = _normalized_terms(included_terms)
        exclusions = _normalized_terms(excluded_title_terms)
        items: list[RawItem] = []
        for entry in channel.findall("item"):
            title = _clean_text(entry.findtext("title"))
            url = _clean_text(entry.findtext("link"))
            date_value = _clean_text(entry.findtext("pubDate"))
            if not all((title, url, date_value)):
                raise ProfessionalMediaPayloadError("MuhasebeTR kaydında zorunlu alan eksik")
            cls._validate_url(url, "muhasebetr.com")
            normalized_title = _normalize_tr(title)
            if any(term in normalized_title for term in exclusions):
                continue
            matches = [term for term in required if term in normalized_title]
            if required and not matches:
                continue
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    published_at=cls._parse_tr_date(date_value),
                    summary="Meslek medyası · MuhasebeTR",
                    metadata={
                        "external_id": f"muhasebetr:{url}",
                        "document_type": "meslek_haberi",
                        "feed_name": "MuhasebeTR",
                        "is_news": True,
                        "publisher": "MuhasebeTR",
                        "matched_terms": matches,
                        "source_endpoint": source_endpoint,
                    },
                )
            )
        return items

    @staticmethod
    def _rendered_text(value: object) -> str:
        if not isinstance(value, Mapping):
            return ""
        return _html_to_text(str(value.get("rendered") or ""))

    @staticmethod
    def _parse_iso_date(value: str, source: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ProfessionalMediaPayloadError(
                f"{source} yayın tarihi ayrıştırılamadı: {value}"
            ) from exc
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=ISTANBUL)
        return parsed.astimezone(ISTANBUL)

    @staticmethod
    def _parse_tr_date(value: str) -> datetime:
        try:
            return datetime.strptime(value, "%d.%m.%Y").replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise ProfessionalMediaPayloadError(
                f"MuhasebeTR yayın tarihi ayrıştırılamadı: {value}"
            ) from exc

    @staticmethod
    def _summary(publisher: str, excerpt: str) -> str:
        if not excerpt:
            return f"Meslek medyası · {publisher}"
        sentence = re.split(r"(?<=[.!?])\s+", excerpt, maxsplit=1)[0]
        if len(sentence) > 220:
            sentence = sentence[:219].rsplit(" ", 1)[0] + "…"
        return f"{publisher} · {sentence}"

    @staticmethod
    def _validate_url(value: str, domain: str) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (hostname == domain or hostname.endswith(f".{domain}")):
            raise ProfessionalMediaPayloadError("Meslek medyası güvenli olmayan bağlantı döndürdü")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _html_to_text(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(html_module.unescape(value))
    return _clean_text(" ".join(parser.parts))


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower().strip()


def _normalized_terms(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_normalize_tr(value) for value in values if value.strip())
