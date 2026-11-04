from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

KGK_ANNOUNCEMENTS_URL = "https://www.kgk.gov.tr/Assignments/1/0/Duyurular-"
KGK_PUBLISHED_URL = "https://www.kgk.gov.tr/Assignments/2/0/Haberler-"
ISTANBUL = ZoneInfo("Europe/Istanbul")
TURKISH_MONTHS = {
    "oca": 1,
    "şub": 2,
    "mar": 3,
    "nis": 4,
    "may": 5,
    "haz": 6,
    "tem": 7,
    "ağu": 8,
    "eyl": 9,
    "eki": 10,
    "kas": 11,
    "ara": 12,
}


class KgkPayloadError(ValueError):
    """Raised when a KGK list page no longer matches its expected shape."""


class _KgkListParser(HTMLParser):
    _FIELDS = {
        "v2-anouncement-item-date-day": "day",
        "v2-anouncement-item-date-month": "month",
        "v2-anouncement-item-date-year": "year",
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
            if tag == "div" and "v2-announcement-item" in classes:
                self._card = {}
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._field is None:
            for class_name, field_name in self._FIELDS.items():
                if class_name in classes:
                    self._start_field(field_name)
                    return
            if tag == "a" and attributes.get("href"):
                self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
                self._start_field("title")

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

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class KgkUpdatesCollector(BaseCollector):
    code = "kgk"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feeds: tuple[tuple[str, str], ...] = (
            ("Duyurular", KGK_ANNOUNCEMENTS_URL),
            ("Standart ve Düzenleme Güncellemeleri", KGK_PUBLISHED_URL),
        ),
        max_items_per_feed: int = 15,
    ) -> None:
        self._client = client
        self._feeds = feeds
        self._max_items_per_feed = max(1, min(max_items_per_feed, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            items: list[RawItem] = []
            for feed_name, url in self._feeds:
                response = client.get(url)
                response.raise_for_status()
                items.extend(
                    self.parse_html(
                        response.text,
                        page_url=str(response.url),
                        feed_name=feed_name,
                        max_items=self._max_items_per_feed,
                    )
                )
            return list({item.url: item for item in items}.values())
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str,
        feed_name: str,
        max_items: int = 15,
    ) -> list[RawItem]:
        parser = _KgkListParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise KgkPayloadError("KGK liste kayıtları bulunamadı")

        items: list[RawItem] = []
        for card in parser.cards[:max_items]:
            required = ("url", "title", "day", "month", "year")
            if any(not card.get(field) for field in required):
                raise KgkPayloadError("KGK liste kaydında zorunlu alan eksik")
            parsed_url = urlparse(card["url"])
            if parsed_url.scheme not in {"http", "https"}:
                continue
            published_at = cls._parse_date(card["day"], card["month"], card["year"])
            external_id = cls._external_id(parsed_url.path)
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=published_at,
                    summary=f"KGK · {feed_name}",
                    metadata={
                        "external_id": external_id,
                        "feed_name": feed_name,
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _parse_date(day: str, month_name: str, year: str) -> datetime:
        normalized_month = (
            month_name.strip().rstrip(".").replace("İ", "i").replace("I", "ı").lower()
        )
        try:
            month = TURKISH_MONTHS[normalized_month]
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except (KeyError, ValueError) as exc:
            raise KgkPayloadError(
                f"KGK yayın tarihi ayrıştırılamadı: {day} {month_name} {year}"
            ) from exc

    @staticmethod
    def _external_id(path: str) -> str:
        detail_match = re.search(r"/ContentAssignmentDetail/(\d+)/", path, flags=re.IGNORECASE)
        if detail_match:
            return detail_match.group(1)
        return unquote(path.rstrip("/").rsplit("/", 1)[-1])


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
