from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

MEVZUAT_ROOT_URL = "https://www.mevzuat.gov.tr/"
MEVZUAT_API_URL = "https://www.mevzuat.gov.tr/Anasayfa/MevzuatDatatable"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class MevzuatPayloadError(ValueError):
    """Raised when the official Mevzuat Bilgi Sistemi response changes shape."""


class _AntiforgeryTokenParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.token: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "input":
            return
        attributes = dict(attrs)
        if (attributes.get("name") or "").casefold() == "antiforgerytoken":
            self.token = (attributes.get("value") or "").strip()


class MevzuatUpdatesCollector(BaseCollector):
    code = "mevzuat"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        root_url: str = MEVZUAT_ROOT_URL,
        api_url: str = MEVZUAT_API_URL,
        max_items: int = 25,
    ) -> None:
        self._client = client
        self._root_url = root_url
        self._api_url = api_url
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "tr-TR,tr;q=0.9",
                "User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)",
            },
        )
        try:
            home_response = client.get(self._root_url)
            home_response.raise_for_status()
            token = self._extract_antiforgery_token(home_response.text)
            current_year = datetime.now(ISTANBUL).year
            response = client.post(
                self._api_url,
                json=self._build_payload(
                    year=current_year,
                    length=self._max_items,
                    antiforgery_token=token,
                ),
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise MevzuatPayloadError("Mevzuat servisi geçerli JSON döndürmedi") from exc
            return self.parse_payload(
                payload,
                source_endpoint=str(response.url),
                max_items=self._max_items,
            )
        finally:
            if owns_client:
                client.close()

    @staticmethod
    def _extract_antiforgery_token(html: str) -> str:
        parser = _AntiforgeryTokenParser()
        parser.feed(html)
        return parser.token or ""

    @staticmethod
    def _build_payload(*, year: int, length: int, antiforgery_token: str) -> dict[str, Any]:
        column = {
            "data": None,
            "name": "",
            "searchable": True,
            "orderable": False,
            "search": {"value": "", "regex": False},
        }
        return {
            "draw": 1,
            "columns": [column.copy(), column.copy(), column.copy()],
            "order": [],
            "start": 0,
            "length": length,
            "search": {"value": "", "regex": False},
            "parameters": {
                "MevzuatTur": "1",
                "YonetmelikMevzuatTur": "OsmanliKanunu",
                "AranacakIfade": "",
                "TamCumle": "false",
                "AranacakYer": "2",
                "MevzuatNo": "",
                "KurumId": "0",
                "AltKurumId": "0",
                "BaslangicTarihi": str(year),
                "BitisTarihi": str(year),
                "antiforgerytoken": antiforgery_token,
            },
        }

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = MEVZUAT_API_URL,
        max_items: int = 25,
    ) -> list[RawItem]:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise MevzuatPayloadError("Mevzuat servisi beklenen kayıt listesini döndürmedi")

        items = [
            cls._parse_entry(entry, source_endpoint=source_endpoint)
            for entry in payload["data"]
        ]
        items.sort(
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )
        return items[: max(1, min(max_items, 100))]

    @classmethod
    def _parse_entry(cls, entry: Any, *, source_endpoint: str) -> RawItem:
        if not isinstance(entry, dict):
            raise MevzuatPayloadError("Mevzuat kaydı nesne değil")
        number = _clean_text(entry.get("mevzuatNo"))
        title = _clean_text(entry.get("mevAdi"))
        gazette_date = _clean_text(entry.get("resmiGazeteTarihi"))
        gazette_number = _clean_text(entry.get("resmiGazeteSayisi"))
        accepted_date = _clean_text(entry.get("kabulTarih"))
        series = _clean_text(entry.get("mevzuatTertip"))
        law_type = _clean_text(entry.get("tur")) or "1"
        if not number or not title or not gazette_date or not series:
            raise MevzuatPayloadError("Mevzuat kaydında zorunlu alan eksik")

        published_at = cls._parse_date(gazette_date)
        raw_url = _clean_text(entry.get("url"))
        if raw_url:
            url = urljoin(MEVZUAT_ROOT_URL, raw_url)
        else:
            url = (
                f"{MEVZUAT_ROOT_URL}mevzuat?MevzuatNo={number}"
                f"&MevzuatTur={law_type}&MevzuatTertip={series}"
            )
        parsed_url = urlparse(url)
        if parsed_url.scheme != "https" or (parsed_url.hostname or "").lower() not in {
            "mevzuat.gov.tr",
            "www.mevzuat.gov.tr",
        }:
            raise MevzuatPayloadError("Mevzuat servisi güvenli olmayan bağlantı döndürdü")

        details = ["Kanun"]
        if gazette_number:
            details.append(f"Resmî Gazete {gazette_date} / {gazette_number}")
        else:
            details.append(f"Resmî Gazete {gazette_date}")
        if accepted_date:
            details.append(f"Kabul {accepted_date}")

        return RawItem(
            url=url,
            title=title,
            published_at=published_at,
            summary=" · ".join(details),
            metadata={
                "external_id": f"{law_type}.{series}.{number}",
                "document_type": "kanun",
                "legislation_number": number,
                "legislation_series": series,
                "official_gazette_date": gazette_date,
                "official_gazette_number": gazette_number,
                "accepted_date": accepted_date,
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _parse_date(value: str) -> datetime:
        match = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", value)
        if match is None:
            raise MevzuatPayloadError(f"Mevzuat yayın tarihi ayrıştırılamadı: {value}")
        day, month, year = (int(part) for part in match.groups())
        try:
            return datetime(year, month, day, tzinfo=ISTANBUL)
        except ValueError as exc:
            raise MevzuatPayloadError(f"Mevzuat yayın tarihi geçersiz: {value}") from exc


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
