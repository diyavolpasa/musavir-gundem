from __future__ import annotations

import re
import ssl
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx
import truststore

from app.collectors.base import BaseCollector, RawItem

KVKK_UPDATES_URL = "https://www.kvkk.gov.tr/Icerik/2015/Duyurular"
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


class KvkkPayloadError(ValueError):
    """Raised when KVKK's official announcements page changes shape."""


class _NewsCardParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._card: dict[str, str] | None = None
        self._card_depth = 0
        self._in_meta = False
        self._meta_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if self._card is None:
            if tag == "div" and "news__box" in classes:
                self._card = {}
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._in_meta:
                self._meta_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if tag == "div" and "news__box-meta" in classes:
            self._in_meta = True
            self._meta_depth = 1
        elif self._in_meta and self._field is None and tag == "a" and attributes.get("href"):
            self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
            self._start_field("title")
        elif self._in_meta and self._field is None and tag == "p" and "date" in classes:
            self._start_field("date")

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        # HTMLParser calls handle_endtag after handle_starttag for XHTML-style
        # void elements such as <img />. Those tags never increased our depth,
        # so decreasing it here would close the announcement card too early.
        if tag in self._VOID_TAGS:
            return
        if self._field is not None:
            self._field_depth -= 1
            if self._field_depth == 0:
                self._card[self._field] = _clean_text(" ".join(self._parts))
                self._field = None
                self._parts = []
        if self._in_meta:
            self._meta_depth -= 1
            if self._meta_depth == 0:
                self._in_meta = False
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


class KvkkUpdatesCollector(BaseCollector):
    code = "kvkk"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = KVKK_UPDATES_URL,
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
            # KVKK'nin sertifika zinciri Windows tarafından doğrulanıyor,
            # ancak Python ile gelen ayrı CA paketi ara sertifikayı bulamıyor.
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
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
        page_url: str = KVKK_UPDATES_URL,
        max_items: int = 20,
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        parser = _NewsCardParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise KvkkPayloadError("KVKK duyuru kartları bulunamadı")

        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        items: list[RawItem] = []
        for card in parser.cards:
            if not card.get("url") or not card.get("title") or not card.get("date"):
                raise KvkkPayloadError("KVKK duyuru kaydında zorunlu alan eksik")
            if any(term in _normalize_tr(card["title"]) for term in exclusions):
                continue
            parsed_url = urlparse(card["url"])
            if parsed_url.scheme != "https" or (parsed_url.hostname or "").lower() not in {
                "kvkk.gov.tr",
                "www.kvkk.gov.tr",
            }:
                raise KvkkPayloadError("KVKK güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_date(card["date"]),
                    summary=f"KVKK · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": cls._external_id(parsed_url),
                        "document_type": document_type,
                        "feed_name": "Duyurular",
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 50)):
                break
        return items

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(
            r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})(?:,\s*.+)?",
            value,
        )
        if match is None:
            raise KvkkPayloadError(f"KVKK duyuru tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise KvkkPayloadError(f"KVKK ay adı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise KvkkPayloadError(f"KVKK duyuru tarihi geçersiz: {value}") from exc

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "veri ihlali" in normalized:
            return "veri_ihlali"
        if "ilke kararı" in normalized or "karar özeti" in normalized:
            return "kurul_karari"
        if "rehber" in normalized or "kılavuz" in normalized:
            return "rehber"
        return "duyuru"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "veri_ihlali": "Veri İhlali Bildirimi",
            "kurul_karari": "Kurul Kararı",
            "rehber": "Rehber",
        }.get(document_type, "Duyuru")

    @staticmethod
    def _external_id(parsed_url: object) -> str:
        path = unquote(getattr(parsed_url, "path", "")).rstrip("/")
        content_match = re.search(r"/Icerik/(\d+)(?:/|$)", path, flags=re.IGNORECASE)
        if content_match:
            return content_match.group(1)
        return path.rsplit("/", 1)[-1]


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
