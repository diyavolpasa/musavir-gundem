from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

HMB_API_URL = "https://www.hmb.gov.tr/portal/v2/posts"
HMB_PUBLIC_URL = "https://www.hmb.gov.tr/duyuru"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class HmbPayloadError(ValueError):
    """Raised when the HMB API no longer matches its expected response shape."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return _clean_text(" ".join(self.parts))


class HmbAnnouncementsCollector(BaseCollector):
    code = "hmb"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = HMB_API_URL,
        categories: tuple[str, ...] = ("bakanlik-duyurulari", "basin-duyurulari"),
        page_size: int = 10,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._categories = categories
        self._page_size = max(1, min(page_size, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            items: list[RawItem] = []
            for category in self._categories:
                response = client.get(
                    self._api_url,
                    params={
                        "per_page": self._page_size,
                        "page": 1,
                        "category_name": category,
                        "_embed": "",
                    },
                )
                response.raise_for_status()
                items.extend(
                    self.parse_payload(
                        response.json(),
                        category=category,
                        source_endpoint=str(response.url),
                    )
                )
            return list({item.url: item for item in items}.values())
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        category: str,
        source_endpoint: str = HMB_API_URL,
    ) -> list[RawItem]:
        if not isinstance(payload, list):
            raise HmbPayloadError("HMB API yanıtı bir kayıt listesi değil")
        items: list[RawItem] = []
        for entry in payload:
            items.append(
                cls._parse_entry(
                    entry,
                    category=category,
                    source_endpoint=source_endpoint,
                )
            )
        return items

    @classmethod
    def _parse_entry(
        cls,
        entry: Any,
        *,
        category: str,
        source_endpoint: str,
    ) -> RawItem:
        if not isinstance(entry, dict):
            raise HmbPayloadError("HMB duyuru kaydı nesne değil")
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
            raise HmbPayloadError("HMB duyuru kaydında zorunlu alan eksik")
        title = cls._html_to_text(title_container.get("rendered"))
        if not title:
            raise HmbPayloadError("HMB duyuru başlığı boş")
        try:
            published_at = datetime.fromisoformat(date_value).replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise HmbPayloadError(f"HMB duyuru tarihi ayrıştırılamadı: {date_value}") from exc

        excerpt = ""
        if isinstance(excerpt_container, dict):
            excerpt = cls._html_to_text(excerpt_container.get("rendered"))
        category_ids = entry.get("categories")
        if not isinstance(category_ids, list):
            category_ids = []
        safe_slug = quote(slug, safe="-")
        return RawItem(
            url=f"{HMB_PUBLIC_URL}/{safe_slug}",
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


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
