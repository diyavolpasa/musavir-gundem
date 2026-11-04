from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TICARET_HOME_URL = "https://ticaret.gov.tr/"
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


class TicaretPayloadError(ValueError):
    """Raised when the Ministry of Trade home-page feed changes shape."""


class _AnnouncementParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._in_section = False
        self._section_depth = 0
        self._card: dict[str, str] | None = None
        self._card_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if not self._in_section:
            if tag == "div" and "__wrapper" in classes and "duyurular" in attributes:
                self._in_section = True
                self._section_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._section_depth += 1
            if self._card is not None:
                self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._card is None and tag == "li":
            self._card = {}
            self._card_depth = 1
        elif self._card is not None and tag == "a" and attributes.get("href"):
            self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
        elif self._card is not None and self._field is None and tag == "p":
            self._start_field("title")
        elif self._card is not None and self._field is None and tag == "span":
            self._start_field("date")

    def handle_endtag(self, _tag: str) -> None:
        if not self._in_section:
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
        self._section_depth -= 1
        if self._section_depth == 0:
            self._in_section = False

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class TicaretUpdatesCollector(BaseCollector):
    code = "ticaret"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        home_url: str = TICARET_HOME_URL,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._home_url = home_url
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
            response = client.get(self._home_url)
            response.raise_for_status()
            return self.parse_html(
                response.text,
                page_url=str(response.url),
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
        page_url: str = TICARET_HOME_URL,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        parser = _AnnouncementParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise TicaretPayloadError("Ticaret Bakanlığı duyuru akışı bulunamadı")

        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        items: list[RawItem] = []
        for card in parser.cards:
            if not card.get("url") or not card.get("title") or not card.get("date"):
                raise TicaretPayloadError("Ticaret Bakanlığı duyurusunda zorunlu alan eksik")
            normalized_title = _normalize_tr(card["title"])
            if any(term in normalized_title for term in exclusions):
                continue
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "ticaret.gov.tr" or hostname.endswith(".ticaret.gov.tr")
            ):
                raise TicaretPayloadError("Ticaret Bakanlığı güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_date(card["date"]),
                    summary=f"Ticaret Bakanlığı · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": unquote(parsed_url.path.rstrip("/").rsplit("/", 1)[-1]),
                        "document_type": document_type,
                        "feed_name": "Ana Sayfa Duyuruları",
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", value)
        if match is None:
            raise TicaretPayloadError(f"Ticaret Bakanlığı tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise TicaretPayloadError(f"Ticaret Bakanlığı ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise TicaretPayloadError(f"Ticaret Bakanlığı tarihi geçersiz: {value}") from exc

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "mersis" in normalized or "bakım" in normalized or "kesinti" in normalized:
            return "sistem_duyurusu"
        if "gümrük" in normalized or "tareks" in normalized:
            return "gumruk"
        if "ihracat" in normalized or "ithalat" in normalized:
            return "dis_ticaret"
        if "e-ticaret" in normalized or "e – ticaret" in normalized:
            return "e_ticaret"
        if "destek" in normalized:
            return "destek"
        return "duyuru"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "sistem_duyurusu": "Sistem Duyurusu",
            "gumruk": "Gümrük",
            "dis_ticaret": "Dış Ticaret",
            "e_ticaret": "E-Ticaret",
            "destek": "Destek",
        }.get(document_type, "Duyuru")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
