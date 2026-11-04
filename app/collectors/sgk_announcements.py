from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

SGK_ANNOUNCEMENTS_URL = "https://www.sgk.gov.tr/duyuru"
ISTANBUL = ZoneInfo("Europe/Istanbul")
TURKISH_MONTHS = {
    "ocak": 1,
    "şubat": 2,
    "mart": 3,
    "nisan": 4,
    "mayıs": 5,
    "haziran": 6,
    "temmuz": 7,
    "ağustos": 8,
    "eylül": 9,
    "ekim": 10,
    "kasım": 11,
    "aralık": 12,
}


class SgkPayloadError(ValueError):
    """Raised when the SGK announcement list no longer matches its expected shape."""


class _SgkAnnouncementParser(HTMLParser):
    _FIELDS = {
        "date-day": "day",
        "date-month": "month",
        "date-year": "year",
        "announcement-title": "title",
        "announcement-link": "department",
    }
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._card: dict[str, str] | None = None
        self._card_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if self._card is None:
            href = attributes.get("href")
            if tag == "a" and href and "announcement-card" in classes:
                self._card = {"url": urljoin(self.page_url, href)}
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._field is None and tag == "div":
            for class_name, field_name in self._FIELDS.items():
                if class_name in classes:
                    self._field = field_name
                    self._field_depth = 1
                    self._parts = []
                    break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, _tag: str) -> None:
        if self._card is None:
            return

        if self._field is not None:
            self._field_depth -= 1
            if self._field_depth == 0:
                self._card[self._field] = _clean_text(" ".join(self._parts))
                self._field = None
                self._parts = []

        self._card_depth -= 1
        if self._card_depth == 0:
            self.cards.append(self._card)
            self._card = None

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)


class SgkAnnouncementsCollector(BaseCollector):
    code = "sgk_duyuru"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = SGK_ANNOUNCEMENTS_URL,
        max_items: int = 10,
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._max_items = max(1, min(max_items, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._list_url)
            response.raise_for_status()
            return self.parse_html(
                response.text,
                page_url=str(response.url),
                max_items=self._max_items,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str,
        max_items: int = 10,
    ) -> list[RawItem]:
        parser = _SgkAnnouncementParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise SgkPayloadError("SGK duyuru kartları bulunamadı")

        page_host = (urlparse(page_url).hostname or "").casefold()
        items: list[RawItem] = []
        for card in parser.cards[:max_items]:
            required = ("url", "title", "day", "month", "year")
            if any(not card.get(field) for field in required):
                raise SgkPayloadError("SGK duyuru kartında zorunlu alan eksik")
            url = card["url"]
            if (urlparse(url).hostname or "").casefold() != page_host:
                continue
            published_at = cls._parse_date(card["day"], card["month"], card["year"])
            department = card.get("department", "")
            external_id = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
            items.append(
                RawItem(
                    url=url,
                    title=card["title"],
                    published_at=published_at,
                    summary=f"Yayımlayan birim: {department}" if department else None,
                    metadata={
                        "external_id": external_id,
                        "department": department,
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _parse_date(day: str, month_name: str, year: str) -> datetime:
        try:
            month = TURKISH_MONTHS[month_name.casefold()]
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except (KeyError, ValueError) as exc:
            raise SgkPayloadError(
                f"SGK duyuru tarihi ayrıştırılamadı: {day} {month_name} {year}"
            ) from exc


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
