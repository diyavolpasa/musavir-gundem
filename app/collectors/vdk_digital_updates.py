from __future__ import annotations

import re
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

VDK_DIGITAL_URL = "https://vdk.hmb.gov.tr/dijitaldenetimsistemleri"
VDK_DIGITAL_API_URL = (
    "https://vdk.hmb.gov.tr/portal/v2//pages?slug=dijitaldenetimsistemleri"
)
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


class VdkDigitalPayloadError(ValueError):
    """Raised when VDK's digital audit announcements page changes shape."""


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
        if self._card is None:
            if tag == "article":
                self._card = {}
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        href = (attributes.get("href") or "").strip()
        if tag == "time" and self._field is None:
            self._start_field("date")
        elif tag == "a" and href and "/duyuru/" in href and not self._card.get("url"):
            self._card["url"] = urljoin(self.page_url, href)
            self._start_field("title")
        elif tag == "p" and self._field is None and self._card.get("url"):
            self._start_field("description")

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


class VdkDigitalUpdatesCollector(BaseCollector):
    code = "vdk_dijital"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = VDK_DIGITAL_API_URL,
        max_items: int = 15,
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._max_items = max(1, min(max_items, 30))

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
            try:
                payload = response.json()
            except ValueError as exc:
                raise VdkDigitalPayloadError("VDK API geçerli JSON döndürmedi") from exc
            return self.parse_payload(payload, max_items=self._max_items)
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(cls, payload: object, *, max_items: int = 15) -> list[RawItem]:
        if not isinstance(payload, list) or len(payload) != 1:
            raise VdkDigitalPayloadError("VDK API sayfa kaydı bulunamadı")
        page = payload[0]
        if not isinstance(page, dict):
            raise VdkDigitalPayloadError("VDK API sayfa kaydı geçersiz")
        content = page.get("content")
        if not isinstance(content, dict) or not isinstance(content.get("rendered"), str):
            raise VdkDigitalPayloadError("VDK API duyuru içeriği bulunamadı")
        return cls.parse_html(
            content["rendered"],
            page_url=VDK_DIGITAL_URL,
            max_items=max_items,
        )

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str = VDK_DIGITAL_URL,
        max_items: int = 15,
        reference_date: date | None = None,
    ) -> list[RawItem]:
        parser = _AnnouncementParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise VdkDigitalPayloadError("VDK dijital denetim duyuruları bulunamadı")

        today = reference_date or datetime.now(ISTANBUL).date()
        current_year = today.year
        previous_month: int | None = None
        items: list[RawItem] = []
        for card in parser.cards:
            required = ("url", "title", "date", "description")
            if any(not card.get(field) for field in required):
                raise VdkDigitalPayloadError("VDK dijital duyurusunda zorunlu alan eksik")
            day, month = cls._parse_day_month(card["date"])
            if previous_month is None and month > today.month:
                current_year -= 1
            elif previous_month is not None and month > previous_month:
                current_year -= 1
            previous_month = month
            try:
                published_at = datetime(current_year, month, day, tzinfo=ISTANBUL)
            except ValueError as exc:
                raise VdkDigitalPayloadError(
                    f"VDK dijital duyuru tarihi geçersiz: {card['date']}"
                ) from exc

            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "hmb.gov.tr" or hostname.endswith(".hmb.gov.tr")
            ):
                raise VdkDigitalPayloadError("VDK güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=published_at,
                    summary=f"VDK · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": unquote(
                            parsed_url.path.rstrip("/").rsplit("/", 1)[-1]
                        ),
                        "document_type": document_type,
                        "feed_name": "Dijital Denetim Sistemleri Duyuruları",
                        "source_description": card["description"],
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 30)):
                break
        return items

    @staticmethod
    def _parse_day_month(value: str) -> tuple[int, int]:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)", value)
        if match is None:
            raise VdkDigitalPayloadError(f"VDK tarihi ayrıştırılamadı: {value}")
        day, month_name = match.groups()
        month = TURKISH_MONTHS.get(month_name.casefold())
        if month is None:
            raise VdkDigitalPayloadError(f"VDK ay adı tanınmadı: {month_name}")
        return int(day), month

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "kılavuz" in normalized:
            return "kilavuz"
        if "eğitim video" in normalized:
            return "egitim"
        if "dilekçe" in normalized:
            return "dilekce_sistemi"
        if "detas" in normalized or "takip sistemi" in normalized or "portal" in normalized:
            return "denetim_takip"
        if "e-inceleme" in normalized or "e-viz" in normalized:
            return "e_inceleme"
        return "sistem_duyurusu"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "kilavuz": "Mükellef Kılavuzu",
            "egitim": "Eğitim İçeriği",
            "dilekce_sistemi": "Dilekçe Sistemi",
            "denetim_takip": "Denetim Takip Sistemi",
            "e_inceleme": "e-İnceleme",
        }.get(document_type, "Sistem Duyurusu")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
