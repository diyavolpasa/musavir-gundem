from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

MUHASEBAT_API_URL = "https://muhasebat.hmb.gov.tr/portal/v2/posts"
MUHASEBAT_PUBLIC_ROOT = "https://muhasebat.hmb.gov.tr/duyuru"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class MuhasebatPayloadError(ValueError):
    """Raised when Muhasebat's official API no longer matches its schema."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return _clean_text(" ".join(self.parts))


class MuhasebatUpdatesCollector(BaseCollector):
    code = "muhasebat"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = MUHASEBAT_API_URL,
        category: str = "genel",
        page_size: int = 25,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._category = category
        self._page_size = max(1, min(page_size, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(
                self._api_url,
                params={
                    "per_page": self._page_size,
                    "page": 1,
                    "category_name": self._category,
                    "_embed": "",
                },
            )
            response.raise_for_status()
            return self.parse_payload(
                response.json(),
                category=self._category,
                source_endpoint=str(response.url),
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        category: str = "genel",
        source_endpoint: str = MUHASEBAT_API_URL,
    ) -> list[RawItem]:
        if not isinstance(payload, list):
            raise MuhasebatPayloadError("Muhasebat API yanıtı bir kayıt listesi değil")
        return [
            cls._parse_entry(
                entry,
                category=category,
                source_endpoint=source_endpoint,
            )
            for entry in payload
        ]

    @classmethod
    def _parse_entry(
        cls,
        entry: Any,
        *,
        category: str,
        source_endpoint: str,
    ) -> RawItem:
        if not isinstance(entry, dict):
            raise MuhasebatPayloadError("Muhasebat duyuru kaydı nesne değil")
        external_id = entry.get("id")
        slug = _clean_text(entry.get("slug"))
        date_value = _clean_text(entry.get("date"))
        title_container = entry.get("title")
        excerpt_container = entry.get("excerpt")
        if (
            external_id is None
            or not slug
            or not date_value
            or not isinstance(title_container, dict)
        ):
            raise MuhasebatPayloadError("Muhasebat duyuru kaydında zorunlu alan eksik")
        title = cls._html_to_text(title_container.get("rendered"))
        if not title:
            raise MuhasebatPayloadError("Muhasebat duyuru başlığı boş")
        try:
            published_at = datetime.fromisoformat(date_value)
        except ValueError as exc:
            raise MuhasebatPayloadError(
                f"Muhasebat duyuru tarihi ayrıştırılamadı: {date_value}"
            ) from exc
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=ISTANBUL)
        else:
            published_at = published_at.astimezone(ISTANBUL)

        excerpt = ""
        if isinstance(excerpt_container, dict):
            excerpt = cls._html_to_text(excerpt_container.get("rendered"))
        category_ids = entry.get("categories")
        if not isinstance(category_ids, list):
            category_ids = []
        public_url = f"{MUHASEBAT_PUBLIC_ROOT}/{quote(slug, safe='_-')}"
        if not cls._is_safe_muhasebat_url(public_url):
            raise MuhasebatPayloadError("Muhasebat bağlantısı güvenli alan adında değil")
        return RawItem(
            url=public_url,
            title=title,
            published_at=published_at,
            summary=cls._one_sentence(excerpt),
            metadata={
                "external_id": str(external_id),
                "feed_category": category,
                "category_ids": ",".join(str(value) for value in category_ids),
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
    def _is_safe_muhasebat_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "hmb.gov.tr" or hostname.endswith(".hmb.gov.tr")
        )


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
