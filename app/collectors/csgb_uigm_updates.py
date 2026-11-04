from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

CSGB_UIGM_UPDATES_URL = "https://www.csgb.gov.tr/uigm/duyurular"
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


class CsgbUigmPayloadError(ValueError):
    """Raised when the official ÇSGB UİGM announcements page changes shape."""


class _AnnouncementParser(HTMLParser):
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
            if tag == "a" and "announcement-item-href" in classes:
                href = (attributes.get("href") or "").strip()
                self._card = {
                    "url": urljoin(self.page_url, href),
                    "title": _clean_text(attributes.get("title")),
                }
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._field is None and tag == "span" and classes.intersection(
            {"day", "moon", "year"}
        ):
            self._start_field(next(iter(classes.intersection({"day", "moon", "year"}))))
        elif self._field is None and tag == "h1" and "title" in classes:
            self._start_field("heading")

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
            if not self._card.get("title"):
                self._card["title"] = self._card.get("heading", "")
            self.cards.append(self._card)
            self._card = None

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class CsgbUigmUpdatesCollector(BaseCollector):
    code = "csgb_uigm"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = CSGB_UIGM_UPDATES_URL,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._list_url = list_url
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
        try:
            response = client.get(self._list_url)
            response.raise_for_status()
            return self.parse_html(
                response.text,
                page_url=str(response.url),
                max_items=self._max_items,
                excluded_title_terms=self._excluded_title_terms,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str = CSGB_UIGM_UPDATES_URL,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        parser = _AnnouncementParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise CsgbUigmPayloadError("ÇSGB UİGM duyuru kartları bulunamadı")

        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        items: list[RawItem] = []
        for card in parser.cards:
            required = ("url", "title", "day", "moon", "year")
            if any(not card.get(field) for field in required):
                raise CsgbUigmPayloadError("ÇSGB UİGM duyurusunda zorunlu alan eksik")
            if any(term in _normalize_tr(card["title"]) for term in exclusions):
                continue
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "csgb.gov.tr" or hostname.endswith(".csgb.gov.tr")
            ):
                raise CsgbUigmPayloadError("ÇSGB UİGM güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_date(
                        f"{card['day']} {card['moon']} {card['year']}"
                    ),
                    summary=f"ÇSGB UİGM · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": unquote(
                            parsed_url.path.rstrip("/").rsplit("/", 1)[-1]
                        ),
                        "document_type": document_type,
                        "feed_name": "Uluslararası İşgücü Duyuruları",
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 50)):
                break
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", value)
        if match is None:
            raise CsgbUigmPayloadError(f"ÇSGB UİGM tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise CsgbUigmPayloadError(f"ÇSGB UİGM ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise CsgbUigmPayloadError(f"ÇSGB UİGM tarihi geçersiz: {value}") from exc

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "muafiyet" in normalized:
            return "muafiyet"
        if "çalışma izni" in normalized or "çalışma izin" in normalized:
            return "calisma_izni"
        if "yönetmelik" in normalized or "mevzuat" in normalized:
            return "mevzuat"
        if "kriter" in normalized:
            return "degerlendirme_kriteri"
        if "sistem" in normalized or "bakım" in normalized or "kesinti" in normalized:
            return "sistem_duyurusu"
        if "rehber" in normalized or "kılavuz" in normalized or "broşür" in normalized:
            return "rehber"
        return "duyuru"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "muafiyet": "Çalışma İzni Muafiyeti",
            "calisma_izni": "Çalışma İzni",
            "mevzuat": "Mevzuat",
            "degerlendirme_kriteri": "Değerlendirme Kriteri",
            "sistem_duyurusu": "Sistem Duyurusu",
            "rehber": "Rehber",
        }.get(document_type, "Duyuru")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
