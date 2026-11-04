from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

SUPPORTS_URL = "https://ka.gov.tr/destekler"
ISTANBUL = ZoneInfo("Europe/Istanbul")
MONTHS = {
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


class DevelopmentAgencyPayloadError(ValueError):
    """Raised when the official support listing changes shape."""


class DevelopmentAgencySupportsCollector(BaseCollector):
    code = "kalkinma_destek"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = SUPPORTS_URL,
        max_items: int = 40,
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        self._validate_url(self._list_url)
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._list_url)
            response.raise_for_status()
            return self.parse_html(
                response.text,
                source_url=str(response.url),
            )[: self._max_items]
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        source_url: str = SUPPORTS_URL,
    ) -> list[RawItem]:
        cls._validate_url(source_url)
        parser = _SupportCardParser()
        parser.feed(html)
        parser.close()
        if not parser.cards:
            raise DevelopmentAgencyPayloadError(
                "Kalkınma Ajansları sayfasında destek kartı bulunamadı"
            )

        items: list[RawItem] = []
        for card in parser.cards:
            url = _clean_text(card.get("url"))
            agency = _clean_text(card.get("agency"))
            title = _clean_text(card.get("title"))
            dates = card.get("dates", [])
            if not isinstance(dates, list) or len(dates) < 2:
                raise DevelopmentAgencyPayloadError("Destek kartında başvuru tarihleri eksik")
            if not all((url, agency, title)):
                raise DevelopmentAgencyPayloadError("Destek kartında zorunlu alan eksik")
            cls._validate_url(url, allow_api=True)
            starts_at = cls._parse_date(str(dates[0]))
            ends_at = cls._parse_date(str(dates[1]))
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    published_at=starts_at,
                    summary=f"{agency} · Destek/çağrı · Son başvuru {ends_at:%d.%m.%Y}",
                    metadata={
                        "document_type": "kalkinma_ajansi_destegi",
                        "feed_name": "Kalkınma Ajansları Güncel Destekler",
                        "agency": agency,
                        "application_start": starts_at.date().isoformat(),
                        "application_end": ends_at.date().isoformat(),
                        "source_endpoint": source_url,
                    },
                )
            )
        return sorted(
            {item.url: item for item in items}.values(),
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", _clean_text(value))
        if match is None:
            raise DevelopmentAgencyPayloadError(f"Destek tarihi ayrıştırılamadı: {value}")
        day, month_name, year = match.groups()
        month = MONTHS.get(_normalize_tr(month_name))
        if month is None:
            raise DevelopmentAgencyPayloadError(f"Destek ayı tanınmadı: {month_name}")
        try:
            return datetime(int(year), month, int(day), tzinfo=ISTANBUL)
        except ValueError as exc:
            raise DevelopmentAgencyPayloadError(f"Destek tarihi geçersiz: {value}") from exc

    @staticmethod
    def _validate_url(value: str, *, allow_api: bool = False) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        allowed = hostname == "ka.gov.tr" or hostname.endswith(".ka.gov.tr")
        if not allow_api and hostname != "ka.gov.tr":
            allowed = False
        if parsed.scheme != "https" or not allowed:
            raise DevelopmentAgencyPayloadError(
                "Kalkınma Ajansları güvenli olmayan bağlantı döndürdü"
            )


class _SupportCardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, object]] = []
        self._card: dict[str, object] | None = None
        self._field: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "a" and "item-card" in classes:
            self._card = {"url": attributes.get("href") or "", "dates": []}
            self._field = None
            return
        if self._card is None:
            return
        if "i-agency-name" in classes:
            self._field = "agency"
        elif "item-description" in classes:
            self._field = "title"
        elif "date-text" in classes:
            self._field = "date"

    def handle_data(self, data: str) -> None:
        if self._card is None or self._field is None:
            return
        if self._field == "date":
            dates = self._card["dates"]
            assert isinstance(dates, list)
            if _clean_text(data):
                dates.append(_clean_text(data))
            return
        current = str(self._card.get(self._field) or "")
        self._card[self._field] = f"{current} {data}"

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if tag in {"span", "div"}:
            self._field = None
        if tag == "a":
            self.cards.append(self._card)
            self._card = None
            self._field = None


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower().strip()
