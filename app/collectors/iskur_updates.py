from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

ISKUR_UPDATES_URL = "https://www.iskur.gov.tr/duyurular/"
ISTANBUL = ZoneInfo("Europe/Istanbul")
TURKISH_MONTHS = {
    "oca": 1,
    "ocak": 1,
    "şub": 2,
    "şubat": 2,
    "mar": 3,
    "mart": 3,
    "nis": 4,
    "nisan": 4,
    "may": 5,
    "mayıs": 5,
    "haz": 6,
    "haziran": 6,
    "tem": 7,
    "temmuz": 7,
    "ağu": 8,
    "ağustos": 8,
    "eyl": 9,
    "eylül": 9,
    "eki": 10,
    "ekim": 10,
    "kas": 11,
    "kasım": 11,
    "ara": 12,
    "aralık": 12,
}


class IskurPayloadError(ValueError):
    """Raised when İŞKUR's official announcements page changes shape."""


class _AnnouncementParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._in_list = False
        self._list_depth = 0
        self._card: dict[str, str] | None = None
        self._card_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if not self._in_list:
            if tag == "ul" and "announcement" in classes:
                self._in_list = True
                self._list_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._list_depth += 1
            if self._card is not None:
                self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._card is None and tag == "li":
            self._card = {}
            self._card_depth = 1
        elif self._card is not None and self._field is None and tag == "div" and "date" in classes:
            self._start_field("date")
        elif self._card is not None and tag == "a" and attributes.get("href"):
            self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
            self._card["title"] = _clean_text(attributes.get("aria-label"))
            if not self._card["title"] and self._field is None:
                self._start_field("title")

    def handle_endtag(self, _tag: str) -> None:
        if not self._in_list:
            return
        if self._field is not None:
            self._field_depth -= 1
            if self._field_depth == 0:
                if self._card is not None:
                    self._card[self._field] = _clean_text(" ".join(self._parts))
                self._field = None
                self._parts = []
        if self._card is not None:
            self._card_depth -= 1
            if self._card_depth == 0:
                self.cards.append(self._card)
                self._card = None
        self._list_depth -= 1
        if self._list_depth == 0:
            self._in_list = False

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class IskurUpdatesCollector(BaseCollector):
    code = "iskur"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = ISKUR_UPDATES_URL,
        page_count: int = 2,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._page_count = max(1, min(page_count, 5))
        self._max_items = max(1, min(max_items, 50))
        self._excluded_title_terms = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        items: list[RawItem] = []
        seen_urls: set[str] = set()
        try:
            for page in range(1, self._page_count + 1):
                response = client.get(self._list_url, params={"page": page})
                response.raise_for_status()
                page_items = self.parse_html(
                    response.text,
                    page_url=str(response.url),
                    excluded_title_terms=self._excluded_title_terms,
                )
                for item in page_items:
                    if item.url in seen_urls:
                        continue
                    seen_urls.add(item.url)
                    items.append(item)
                    if len(items) >= self._max_items:
                        return items
            return items
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str = ISKUR_UPDATES_URL,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        parser = _AnnouncementParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise IskurPayloadError("İŞKUR duyuru listesi bulunamadı")

        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        items: list[RawItem] = []
        for card in parser.cards:
            if not card.get("url") or not card.get("title") or not card.get("date"):
                raise IskurPayloadError("İŞKUR duyurusunda zorunlu alan eksik")
            if any(term in _normalize_tr(card["title"]) for term in exclusions):
                continue
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "iskur.gov.tr" or hostname.endswith(".iskur.gov.tr")
            ):
                raise IskurPayloadError("İŞKUR güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_date(card["date"]),
                    summary=f"İŞKUR · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": unquote(
                            parsed_url.path.rstrip("/").rsplit("/", 1)[-1]
                        ),
                        "document_type": document_type,
                        "feed_name": "Duyurular",
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", value)
        if match is None:
            raise IskurPayloadError(f"İŞKUR duyuru tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise IskurPayloadError(f"İŞKUR ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise IskurPayloadError(f"İŞKUR duyuru tarihi geçersiz: {value}") from exc

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "engelli" in normalized or "eski hükümlü" in normalized or "hibe" in normalized:
            return "hibe_destegi"
        if "teşvik" in normalized or "destek" in normalized:
            return "tesvik_destek"
        if "işbaşı eğitim" in normalized or "mesleki eğitim" in normalized:
            return "egitim_programi"
        if "işsizlik sigortası" in normalized or "kısa çalışma" in normalized:
            return "issizlik_sigortasi"
        return "duyuru"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "hibe_destegi": "Hibe ve Proje Desteği",
            "tesvik_destek": "Teşvik ve Destek",
            "egitim_programi": "Eğitim Programı",
            "issizlik_sigortasi": "İşsizlik Sigortası",
        }.get(document_type, "Duyuru")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
