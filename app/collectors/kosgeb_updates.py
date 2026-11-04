from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

KOSGEB_SEARCH_URL = "https://www.kosgeb.gov.tr/site/tr/genel/arama"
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


class KosgebPayloadError(ValueError):
    """Raised when KOSGEB's official search feed changes shape."""


class _SearchResultParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._row: dict[str, str] | None = None
        self._row_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []
        self._small_index = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if self._row is None:
            if tag == "tr":
                self._row = {}
                self._row_depth = 1
                self._small_index = 0
            return

        if tag not in self._VOID_TAGS:
            self._row_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._field is None and tag == "small":
            self._small_index += 1
            self._start_field("category" if self._small_index == 1 else "date")
        elif tag == "a" and attributes.get("href"):
            href = (attributes["href"] or "").strip()
            if "/site/tr/genel/detay/" in href:
                self._row["url"] = urljoin(self.page_url, href)
        elif self._field is None and tag == "div" and "title" in classes:
            self._start_field("title")
        elif self._field is None and tag == "div" and "metin" in classes:
            self._start_field("description")

    def handle_endtag(self, _tag: str) -> None:
        if self._row is None:
            return
        if self._field is not None:
            self._field_depth -= 1
            if self._field_depth == 0:
                self._row[self._field] = _clean_text(" ".join(self._parts))
                self._field = None
                self._parts = []
        self._row_depth -= 1
        if self._row_depth == 0:
            if self._row.get("url"):
                self.cards.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class KosgebUpdatesCollector(BaseCollector):
    code = "kosgeb"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        search_url: str = KOSGEB_SEARCH_URL,
        query: str = "destek",
        max_items: int = 10,
        excluded_title_terms: tuple[str, ...] = (),
        excluded_categories: tuple[str, ...] = ("Slider",),
    ) -> None:
        self._client = client
        self._search_url = search_url
        self._query = query.strip() or "destek"
        self._max_items = max(1, min(max_items, 25))
        self._excluded_title_terms = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        self._excluded_categories = {
            _normalize_tr(category).strip()
            for category in excluded_categories
            if category.strip()
        }

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._search_url, params={"ara": self._query})
            response.raise_for_status()
            return self.parse_html(
                response.text,
                page_url=str(response.url),
                max_items=self._max_items,
                excluded_title_terms=self._excluded_title_terms,
                excluded_categories=tuple(self._excluded_categories),
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str = KOSGEB_SEARCH_URL,
        max_items: int = 10,
        excluded_title_terms: tuple[str, ...] = (),
        excluded_categories: tuple[str, ...] = ("Slider",),
    ) -> list[RawItem]:
        parser = _SearchResultParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise KosgebPayloadError("KOSGEB destek arama sonuçları bulunamadı")

        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        excluded_types = {
            _normalize_tr(category).strip()
            for category in excluded_categories
            if category.strip()
        }
        items: list[RawItem] = []
        seen_titles: set[str] = set()
        for card in parser.cards:
            required = ("url", "category", "date", "title")
            if any(not card.get(field) for field in required):
                raise KosgebPayloadError("KOSGEB destek kaydında zorunlu alan eksik")
            normalized_title = _normalize_tr(card["title"])
            if _normalize_tr(card["category"]) in excluded_types:
                continue
            if any(term in normalized_title for term in exclusions):
                continue
            if normalized_title in seen_titles:
                continue
            seen_titles.add(normalized_title)
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "kosgeb.gov.tr" or hostname.endswith(".kosgeb.gov.tr")
            ):
                raise KosgebPayloadError("KOSGEB güvenli olmayan bağlantı döndürdü")
            external_id = cls._external_id(parsed_url.path)
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_date(card["date"]),
                    summary=f"KOSGEB · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": external_id,
                        "document_type": document_type,
                        "feed_name": "Destek Arama Sonuçları",
                        "result_category": card["category"],
                        "source_description": card.get("description", ""),
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 25)):
                break
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", value)
        if match is None:
            raise KosgebPayloadError(f"KOSGEB tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise KosgebPayloadError(f"KOSGEB ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise KosgebPayloadError(f"KOSGEB tarihi geçersiz: {value}") from exc

    @staticmethod
    def _external_id(path: str) -> str:
        match = re.search(r"/detay/(\d+)(?:/|$)", path)
        if match is None:
            raise KosgebPayloadError("KOSGEB detay kimliği bulunamadı")
        return match.group(1)

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "başvuru" in normalized or "başvurular" in normalized:
            return "basvuru_donemi"
        if "çağrı" in normalized:
            return "destek_cagrisi"
        if "istihdam" in normalized:
            return "istihdam_destegi"
        if "kredi" in normalized or "finansman" in normalized or "fon" in normalized:
            return "finansman"
        if "dijital" in normalized or "yapay zekâ" in normalized or "yapay zeka" in normalized:
            return "dijital_donusum"
        return "destek_programi"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "basvuru_donemi": "Başvuru Dönemi",
            "destek_cagrisi": "Destek Çağrısı",
            "istihdam_destegi": "İstihdam Desteği",
            "finansman": "Finansman Desteği",
            "dijital_donusum": "Dijital Dönüşüm Desteği",
        }.get(document_type, "Destek Programı")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
