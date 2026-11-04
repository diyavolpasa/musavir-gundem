from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TUIK_API_URL = "https://veriportali.tuik.gov.tr/api/tr/press/latest"
TUIK_PORTAL_ROOT = "https://veriportali.tuik.gov.tr"
ISTANBUL = ZoneInfo("Europe/Istanbul")
_PRESS_PATH = re.compile(r"^/tr/press/(?P<id>[0-9]+)$")


class TuikPayloadError(ValueError):
    """Raised when the TÜİK press-release feed no longer matches its schema."""


class TuikPressReleaseCollector(BaseCollector):
    code = "tuik_bulten"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = TUIK_API_URL,
        max_items: int = 50,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._max_items = max(1, min(max_items, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/141 Safari/537.36 "
                    "MusavirGundem/0.1"
                ),
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://veriportali.tuik.gov.tr/tr/press-releases",
            },
        )
        try:
            response = client.get(self._api_url)
            response.raise_for_status()
            return self.parse_payload(
                response.json(),
                source_endpoint=str(response.url),
                max_items=self._max_items,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = TUIK_API_URL,
        max_items: int = 50,
    ) -> list[RawItem]:
        if not isinstance(payload, dict):
            raise TuikPayloadError("TÜİK API yanıtı bir nesne değil")
        if payload.get("isError") is not False:
            message = _clean_text(payload.get("message")) or "bilinmeyen API hatası"
            raise TuikPayloadError(f"TÜİK API hata bildirdi: {message}")
        entries = payload.get("data")
        if not isinstance(entries, list):
            raise TuikPayloadError("TÜİK API yanıtında bülten listesi yok")

        bulletin_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise TuikPayloadError("TÜİK güncel yayın kaydı nesne değil")
            if "typeId" not in entry:
                raise TuikPayloadError("TÜİK güncel yayın kaydında typeId alanı yok")
            if entry["typeId"] == 1:
                bulletin_entries.append(entry)

        limit = max(1, min(max_items, 50))
        items = [
            cls._parse_entry(entry, source_endpoint=source_endpoint)
            for entry in bulletin_entries[:limit]
        ]
        return list({item.url: item for item in items}.values())

    @classmethod
    def _parse_entry(cls, entry: Any, *, source_endpoint: str) -> RawItem:
        if not isinstance(entry, dict):
            raise TuikPayloadError("TÜİK bülten kaydı nesne değil")
        name = _clean_text(entry.get("name"))
        period = _clean_text(entry.get("period"))
        date_value = _clean_text(entry.get("date"))
        path = _clean_text(entry.get("url"))
        release_type = _clean_text(entry.get("type"))
        type_id = entry.get("typeId")
        match = _PRESS_PATH.fullmatch(path)
        if not name or not period or not date_value or not match:
            raise TuikPayloadError("TÜİK bülten kaydında zorunlu alan eksik veya geçersiz")

        try:
            published_at = datetime.fromisoformat(date_value)
        except ValueError as exc:
            raise TuikPayloadError(f"TÜİK bülten tarihi ayrıştırılamadı: {date_value}") from exc
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=ISTANBUL)
        else:
            published_at = published_at.astimezone(ISTANBUL)

        public_url = urljoin(TUIK_PORTAL_ROOT, path)
        if not cls._is_safe_tuik_url(public_url):
            raise TuikPayloadError("TÜİK bülten bağlantısı güvenli alan adında değil")

        return RawItem(
            url=public_url,
            title=f"{name} — {period}",
            published_at=published_at,
            summary=f"TÜİK, {name} verisini {period} dönemi için yayımladı.",
            metadata={
                "external_id": match.group("id"),
                "period": period,
                "release_type": release_type,
                "type_id": type_id,
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _is_safe_tuik_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "tuik.gov.tr" or hostname.endswith(".tuik.gov.tr")
        )


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
