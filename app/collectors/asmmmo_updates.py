from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

ASMMMO_UPDATES_URL = "https://www.asmmmo.org.tr/haberler/mevzuat-duyurulari"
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


class AsmmmoPayloadError(ValueError):
    """Raised when Ankara SMMMO's legislation list changes shape."""


class _NewsCardParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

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
            if tag == "a" and "news-list__card" in classes and attributes.get("href"):
                self._card = {
                    "url": urljoin(self.page_url, (attributes["href"] or "").strip())
                }
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1
        if self._field is None and tag == "h3" and "news-list__card-title" in classes:
            self._start_field("title")
        elif self._field is None and tag == "span" and "news-list__card-date" in classes:
            self._start_field("date")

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

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class AsmmmoUpdatesCollector(BaseCollector):
    code = "asmmmo"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = ASMMMO_UPDATES_URL,
        max_items: int = 20,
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
        page_url: str = ASMMMO_UPDATES_URL,
        max_items: int = 20,
    ) -> list[RawItem]:
        parser = _NewsCardParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise AsmmmoPayloadError("Ankara SMMMO mevzuat duyuruları bulunamadı")

        items: list[RawItem] = []
        for card in parser.cards[: max(1, min(max_items, 50))]:
            if not card.get("url") or not card.get("title") or not card.get("date"):
                raise AsmmmoPayloadError("Ankara SMMMO duyuru kaydında zorunlu alan eksik")
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or hostname not in {
                "asmmmo.org.tr",
                "www.asmmmo.org.tr",
            }:
                raise AsmmmoPayloadError("Ankara SMMMO güvenli olmayan bağlantı döndürdü")
            published_at = cls._parse_date(card["date"])
            external_id = unquote(parsed_url.path.rstrip("/").rsplit("/", 1)[-1])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=published_at,
                    summary="Ankara SMMMO · Mevzuat Duyuruları",
                    metadata={
                        "external_id": external_id,
                        "feed_name": "Mevzuat Duyuruları",
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", value)
        if match is None:
            raise AsmmmoPayloadError(f"Ankara SMMMO tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise AsmmmoPayloadError(f"Ankara SMMMO ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise AsmmmoPayloadError(f"Ankara SMMMO tarihi geçersiz: {value}") from exc


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
