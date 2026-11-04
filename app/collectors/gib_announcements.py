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

GIB_API_URL = "https://gib.gov.tr/api/gibportal/duyuru/listPublish"
GIB_ARCHIVE_URL = "https://gib.gov.tr/duyuru-arsivi/guncel"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class GibPayloadError(ValueError):
    """Raised when GİB returns an unexpected response schema."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", unescape(" ".join(self.parts))).strip()


class GibAnnouncementsCollector(BaseCollector):
    code = "gib_duyuru"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        page_size: int = 20,
        api_url: str = GIB_API_URL,
    ) -> None:
        self._client = client
        self._page_size = page_size
        self._api_url = api_url

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.post(
                self._api_url,
                params={
                    "preview": "false",
                    "page": 0,
                    "size": self._page_size,
                    "sortFieldName": "startdate",
                    "sortType": "DESC",
                },
                json={"type": 0, "ilkodu": "UNIVERSAL"},
            )
            response.raise_for_status()
            return self.parse_payload(response.json())
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(cls, payload: Any) -> list[RawItem]:
        if not isinstance(payload, dict) or payload.get("status") != 200:
            raise GibPayloadError("GİB API başarılı bir durum kodu döndürmedi")
        container = payload.get("resultContainer")
        if not isinstance(container, dict) or not isinstance(container.get("content"), list):
            raise GibPayloadError("GİB API yanıtında resultContainer.content bulunamadı")

        items: list[RawItem] = []
        for entry in container["content"]:
            items.append(cls._parse_entry(entry))
        return items

    @classmethod
    def _parse_entry(cls, entry: Any) -> RawItem:
        if not isinstance(entry, dict):
            raise GibPayloadError("GİB duyuru kaydı nesne değil")
        external_id = entry.get("id")
        title = cls._clean_text(entry.get("title"))
        slug = cls._clean_text(entry.get("slug"))
        start_date = cls._clean_text(entry.get("startdate"))
        if external_id is None or not title or not slug or not start_date:
            raise GibPayloadError("GİB duyuru kaydında zorunlu alan eksik")
        try:
            published_at = datetime.fromisoformat(start_date).replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise GibPayloadError(f"GİB duyuru tarihi ayrıştırılamadı: {start_date}") from exc

        description = cls._html_to_text(entry.get("description"))
        fallback_summary = cls._clean_text(entry.get("summary"))
        summary = cls._one_sentence(description or fallback_summary)
        safe_slug = quote(slug, safe="_:-")
        return RawItem(
            url=f"{GIB_ARCHIVE_URL}/{safe_slug}",
            title=title,
            published_at=published_at,
            summary=summary,
            metadata={
                "external_id": str(external_id),
                "announcement_type": str(entry.get("type", "")),
                "source_endpoint": GIB_API_URL,
            },
        )

    @staticmethod
    def _clean_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @staticmethod
    def _html_to_text(value: Any) -> str:
        if not value:
            return ""
        parser = _HtmlTextExtractor()
        parser.feed(str(value))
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

