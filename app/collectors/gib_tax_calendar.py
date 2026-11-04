from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

GIB_TAX_CALENDAR_API_URL = (
    "https://gib.gov.tr/api/gibportal/vergiTakvimi/specification/listAll"
)
GIB_TAX_CALENDAR_URL = "https://gib.gov.tr/vergi-takvimi"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class GibTaxCalendarPayloadError(ValueError):
    """Raised when GİB's tax-calendar response shape changes."""


class GibTaxCalendarCollector(BaseCollector):
    code = "gib_takvim"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = GIB_TAX_CALENDAR_API_URL,
        window_days: int = 45,
        whole_year: bool = False,
        page_size: int = 100,
        today_provider: Callable[[], date] | None = None,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._window_days = max(1, min(window_days, 180))
        self._whole_year = whole_year
        self._page_size = max(100, min(page_size, 2000))
        self._today_provider = today_provider or (lambda: datetime.now(ISTANBUL).date())

    def fetch(self) -> list[RawItem]:
        today = self._today_provider()
        if self._whole_year:
            lower_bound = date(today.year - 1, 12, 31)
            upper_bound = date(today.year + 1, 1, 1)
        else:
            upper_bound = today + timedelta(days=self._window_days + 1)
            lower_bound = today - timedelta(days=1)
        request_body = {
            "globalOperator": "AND",
            "searchRequestListDTOS": [
                self._date_filter("GREATER_THAN", lower_bound, time(23, 59, 59)),
                self._date_filter("LESS_THAN", upper_bound, time.min),
            ],
        }
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.post(
                self._api_url,
                params={
                    "page": 0,
                    "size": self._page_size,
                    "sortFieldName": "stopdate",
                    "sortType": "ASC",
                },
                json=request_body,
            )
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
        source_endpoint: str = GIB_TAX_CALENDAR_API_URL,
    ) -> list[RawItem]:
        if not isinstance(payload, dict) or payload.get("status") != 200:
            raise GibTaxCalendarPayloadError(
                "GİB vergi takvimi API başarılı bir durum kodu döndürmedi"
            )
        entries = payload.get("resultContainer")
        if not isinstance(entries, list):
            raise GibTaxCalendarPayloadError(
                "GİB vergi takvimi API yanıtında resultContainer listesi bulunamadı"
            )
        return [cls._parse_entry(entry, source_endpoint=source_endpoint) for entry in entries]

    @classmethod
    def _parse_entry(cls, entry: Any, *, source_endpoint: str) -> RawItem:
        if not isinstance(entry, dict):
            raise GibTaxCalendarPayloadError("GİB vergi takvimi kaydı nesne değil")
        external_id = entry.get("id")
        title = cls._clean_text(entry.get("title"))
        start_value = cls._clean_text(entry.get("startdate"))
        deadline_value = cls._clean_text(entry.get("stopdate"))
        if external_id is None or not title or not start_value or not deadline_value:
            raise GibTaxCalendarPayloadError(
                "GİB vergi takvimi kaydında zorunlu alan eksik"
            )
        try:
            start_at = datetime.fromisoformat(start_value).replace(tzinfo=ISTANBUL)
            deadline_at = datetime.fromisoformat(deadline_value).replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise GibTaxCalendarPayloadError(
                f"GİB vergi takvimi tarihi ayrıştırılamadı: {deadline_value}"
            ) from exc

        description = cls._clean_text(entry.get("description"))
        query = urlencode({"selectedDate": deadline_at.date().isoformat()})
        return RawItem(
            url=f"{GIB_TAX_CALENDAR_URL}?{query}#yukumluluk-{external_id}",
            title=title,
            published_at=deadline_at,
            summary=cls._shorten(description),
            metadata={
                "external_id": str(external_id),
                "start_date": start_at.date().isoformat(),
                "deadline": deadline_at.date().isoformat(),
                "subject": cls._clean_text(entry.get("subject")),
                "tax_type": cls._clean_text(entry.get("taxType")),
                "period": cls._clean_text(entry.get("periodDescription")),
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _date_filter(operation: str, day: date, at_time: time) -> dict[str, object]:
        value = datetime.combine(day, at_time).isoformat()
        return {
            "column": "stopdate",
            "value": value,
            "joinTable": "subject",
            "operation": operation,
            "formatDate": True,
            "formatBoolean": False,
        }

    @staticmethod
    def _clean_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @staticmethod
    def _shorten(value: str, limit: int = 220) -> str | None:
        if not value:
            return None
        if len(value) <= limit:
            return value
        shortened = value[: limit - 1].rsplit(" ", 1)[0]
        return f"{shortened}…"
