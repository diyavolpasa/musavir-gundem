from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

GIB_ANNOUNCEMENTS_API_URL = "https://gib.gov.tr/api/gibportal/duyuru/listPublish"
GIB_SYSTEM_ARCHIVE_URL = "https://gib.gov.tr/duyuru-arsivi/sistem-uygulama"
ISTANBUL = ZoneInfo("Europe/Istanbul")

SYSTEM_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"\be[-\s]+beyan(?:name)?\b",
        r"\belektronik beyanname\b",
        r"\bbeyanname duzenleme programi\b",
        r"\bbeyanname sistemi\b",
    )
)
OPERATIONAL_PATTERN = re.compile(
    r"\b(degisiklik|guncellen\w*|uygulamaya acil\w*|test ortam\w*|"
    r"planli bakim|bakim calisma\w*|hizmet kesintisi|entegrasyon)\b"
)


class GibEdeclarationPayloadError(ValueError):
    """Raised when GİB's system-announcement response shape changes."""


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", unescape(" ".join(self.parts))).strip()


class GibEdeclarationCollector(BaseCollector):
    code = "ebeyan"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = GIB_ANNOUNCEMENTS_API_URL,
        page_size: int = 150,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._page_size = max(20, min(page_size, 200))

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
                json={"type": 2, "ilkodu": "UNIVERSAL"},
            )
            response.raise_for_status()
            return self.parse_payload(response.json(), source_endpoint=str(response.url))
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = GIB_ANNOUNCEMENTS_API_URL,
    ) -> list[RawItem]:
        if not isinstance(payload, dict) or payload.get("status") != 200:
            raise GibEdeclarationPayloadError(
                "GİB sistem API başarılı bir durum kodu döndürmedi"
            )
        container = payload.get("resultContainer")
        if not isinstance(container, dict) or not isinstance(container.get("content"), list):
            raise GibEdeclarationPayloadError(
                "GİB sistem API yanıtında resultContainer.content bulunamadı"
            )

        items: list[RawItem] = []
        for entry in container["content"]:
            if not isinstance(entry, dict):
                raise GibEdeclarationPayloadError("GİB e-Beyanname duyuru kaydı nesne değil")
            if cls._is_edeclaration_entry(entry):
                items.append(cls._parse_entry(entry, source_endpoint=source_endpoint))
        return items

    @classmethod
    def _is_edeclaration_entry(cls, entry: dict[str, Any]) -> bool:
        text = " ".join(
            cls._html_to_text(entry.get(field))
            for field in ("title", "summary", "description")
        )
        normalized = cls._normalize(text)
        if any(pattern.search(normalized) for pattern in SYSTEM_PATTERNS):
            return True
        return "beyanname" in normalized and bool(OPERATIONAL_PATTERN.search(normalized))

    @classmethod
    def _parse_entry(cls, entry: dict[str, Any], *, source_endpoint: str) -> RawItem:
        title = cls._clean_text(entry.get("title"))
        start_value = cls._clean_text(entry.get("startdate"))
        if not title or not start_value:
            raise GibEdeclarationPayloadError(
                "GİB e-Beyanname kaydında zorunlu alan eksik"
            )
        try:
            published_at = datetime.fromisoformat(start_value).replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise GibEdeclarationPayloadError(
                f"GİB e-Beyanname duyuru tarihi ayrıştırılamadı: {start_value}"
            ) from exc

        url = cls._entry_url(entry)
        summary = cls._html_to_text(entry.get("summary"))
        if not summary:
            summary = cls._html_to_text(entry.get("description"))
        return RawItem(
            url=url,
            title=title,
            published_at=published_at,
            summary=cls._one_sentence(summary),
            metadata={
                "external_id": cls._external_id(entry, url),
                "announcement_type": "sistem-uygulama",
                "source_endpoint": source_endpoint,
            },
        )

    @classmethod
    def _entry_url(cls, entry: dict[str, Any]) -> str:
        candidate = cls._clean_text(entry.get("url"))
        if candidate:
            parsed = urlsplit(candidate)
            hostname = (parsed.hostname or "").lower()
            if parsed.scheme == "https" and (
                hostname == "gib.gov.tr" or hostname.endswith(".gib.gov.tr")
            ):
                return candidate
        slug = cls._clean_text(entry.get("slug"))
        if slug:
            return f"{GIB_SYSTEM_ARCHIVE_URL}/{quote(slug, safe='_:-')}"
        raise GibEdeclarationPayloadError(
            "GİB e-Beyanname kaydında güvenli bağlantı bulunamadı"
        )

    @classmethod
    def _external_id(cls, entry: dict[str, Any], url: str) -> str:
        value = entry.get("id")
        if value not in (None, 0, "0"):
            return str(value)
        fragment = urlsplit(url).fragment.rsplit("/", 1)[-1]
        return fragment or sha256(url.encode("utf-8")).hexdigest()[:24]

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
    def _normalize(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", value.casefold().replace("ı", "i"))
        return "".join(char for char in decomposed if not unicodedata.combining(char))

    @staticmethod
    def _one_sentence(value: str, limit: int = 220) -> str | None:
        if not value:
            return None
        sentence = re.split(r"(?<=[.!?])\s+", value, maxsplit=1)[0]
        if len(sentence) <= limit:
            return sentence
        shortened = sentence[: limit - 1].rsplit(" ", 1)[0]
        return f"{shortened}…"
