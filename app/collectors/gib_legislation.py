from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

GIB_LEGISLATION_API_URL = "https://gib.gov.tr/api/gibportal/search/mevzuatLastAdded"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class GibLegislationPayloadError(ValueError):
    """Raised when GİB's latest-legislation response shape changes."""


class GibLegislationCollector(BaseCollector):
    code = "gib_mevzuat"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = GIB_LEGISLATION_API_URL,
    ) -> None:
        self._client = client
        self._api_url = api_url

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._api_url)
            response.raise_for_status()
            return self.parse_payload(response.json(), source_endpoint=str(response.url))
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = GIB_LEGISLATION_API_URL,
    ) -> list[RawItem]:
        if not isinstance(payload, dict) or payload.get("status") != 200:
            raise GibLegislationPayloadError("GİB mevzuat API başarılı bir durum kodu döndürmedi")
        container = payload.get("resultContainer")
        if not isinstance(container, dict) or not isinstance(container.get("results"), list):
            raise GibLegislationPayloadError(
                "GİB mevzuat API yanıtında resultContainer.results bulunamadı"
            )
        return [
            cls._parse_entry(entry, source_endpoint=source_endpoint)
            for entry in container["results"]
        ]

    @classmethod
    def _parse_entry(cls, entry: Any, *, source_endpoint: str) -> RawItem:
        if not isinstance(entry, dict):
            raise GibLegislationPayloadError("GİB mevzuat kaydı nesne değil")

        entity_type = cls._clean_text(entry.get("entityType"))
        title = cls._clean_text(entry.get("text"))
        url = cls._clean_text(entry.get("url"))
        if not entity_type or not title or not url:
            raise GibLegislationPayloadError("GİB mevzuat kaydında zorunlu alan eksik")
        if not url.startswith("https://gib.gov.tr/"):
            raise GibLegislationPayloadError("GİB mevzuat kaydında beklenmeyen bağlantı")

        date_value = cls._clean_text(entry.get("resmiGazeteTarih"))
        published_at: datetime | None = None
        if date_value:
            try:
                published_at = datetime.fromisoformat(date_value).replace(tzinfo=ISTANBUL)
            except ValueError as exc:
                raise GibLegislationPayloadError(
                    f"GİB mevzuat tarihi ayrıştırılamadı: {date_value}"
                ) from exc

        law_number = cls._clean_text(entry.get("kanunNo"))
        law_title = cls._clean_text(entry.get("kanunTitle"))
        gazette_number = cls._clean_text(entry.get("resmiGazeteSayi"))
        summary_parts = []
        if law_title:
            summary_parts.append(f"{law_number} sayılı {law_title}" if law_number else law_title)
        if gazette_number:
            summary_parts.append(f"Resmî Gazete: {gazette_number}")

        external_id = url.rstrip("/").rsplit("/", 1)[-1]
        return RawItem(
            url=url,
            title=title,
            published_at=published_at,
            summary=" · ".join(summary_parts) or None,
            metadata={
                "external_id": external_id,
                "legislation_type": entity_type,
                "law_number": law_number,
                "law_title": law_title,
                "gazette_number": gazette_number,
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _clean_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()
