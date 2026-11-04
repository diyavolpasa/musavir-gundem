from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TUIK_CALENDAR_API = (
    "https://www.tuik.gov.tr/Kurumsal/GetYillikHaberBulteniListesi?yil={year}"
)
TUIK_CALENDAR_URL = "https://www.tuik.gov.tr/Kurumsal/Veri_Takvimi"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class TuikCalendarPayloadError(ValueError):
    """Raised when the TÜİK release calendar no longer matches its schema."""


class TuikReleaseCalendarCollector(BaseCollector):
    code = "tuik_takvim"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url_template: str = TUIK_CALENDAR_API,
        horizon_days: int = 120,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._api_url_template = api_url_template
        self._horizon_days = max(7, min(horizon_days, 366))
        self._now_provider = now_provider or (lambda: datetime.now(ISTANBUL))

    def fetch(self) -> list[RawItem]:
        now = self._now_provider()
        if now.tzinfo is None:
            now = now.replace(tzinfo=ISTANBUL)
        else:
            now = now.astimezone(ISTANBUL)
        api_url = self._api_url_template.format(year=now.year)
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={
                "User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)",
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{TUIK_CALENDAR_URL}?v=1.0.26",
            },
        )
        try:
            response = client.get(api_url)
            response.raise_for_status()
            return self.parse_payload(
                response.json(),
                source_endpoint=str(response.url),
                now=now,
                horizon_days=self._horizon_days,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = TUIK_CALENDAR_API,
        now: datetime | None = None,
        horizon_days: int = 120,
    ) -> list[RawItem]:
        if not isinstance(payload, dict):
            raise TuikCalendarPayloadError("TÜİK takvim yanıtı bir nesne değil")
        upcoming = payload.get("yayindaOlmayanlarList")
        published = payload.get("yayindaOlanlarList")
        if not isinstance(upcoming, list) or not isinstance(published, list):
            raise TuikCalendarPayloadError("TÜİK takvim listeleri yanıtta bulunamadı")

        current = now or datetime.now(ISTANBUL)
        if current.tzinfo is None:
            current = current.replace(tzinfo=ISTANBUL)
        else:
            current = current.astimezone(ISTANBUL)
        last_day = current.date() + timedelta(days=max(7, min(horizon_days, 366)))

        items: list[RawItem] = []
        for entry in upcoming:
            if not isinstance(entry, dict):
                raise TuikCalendarPayloadError("TÜİK takvim kaydı nesne değil")
            if _clean_text(entry.get("sorumluKisaAd")) != "TÜİK":
                continue
            item = cls._parse_entry(entry, source_endpoint=source_endpoint)
            if item.published_at is None:
                continue
            if current.date() <= item.published_at.date() <= last_day:
                items.append(item)

        return sorted(items, key=lambda item: item.published_at or current)

    @classmethod
    def _parse_entry(cls, entry: dict[str, Any], *, source_endpoint: str) -> RawItem:
        name = _clean_text(entry.get("adi"))
        period = _clean_text(entry.get("donemi"))
        date_value = _clean_text(entry.get("gTarih"))
        institution = _clean_text(entry.get("sorumluKurum"))
        unit = _clean_text(entry.get("birimi"))
        if not name or not period or not date_value or not institution:
            raise TuikCalendarPayloadError("TÜİK takvim kaydında zorunlu alan eksik")
        try:
            scheduled_at = datetime.fromisoformat(date_value)
        except ValueError as exc:
            raise TuikCalendarPayloadError(
                f"TÜİK takvim tarihi ayrıştırılamadı: {date_value}"
            ) from exc
        if scheduled_at.tzinfo is None:
            scheduled_at = scheduled_at.replace(tzinfo=ISTANBUL)
        else:
            scheduled_at = scheduled_at.astimezone(ISTANBUL)

        identity = "|".join((name, period, scheduled_at.isoformat()))
        external_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
        query = urlencode({"yil": scheduled_at.year, "kayit": external_id})
        public_url = f"{TUIK_CALENDAR_URL}?{query}"
        summary = (
            f"TÜİK, {name} bültenini {scheduled_at:%d.%m.%Y} tarihinde "
            f"saat {scheduled_at:%H:%M}'te yayımlamayı planlıyor."
        )
        return RawItem(
            url=public_url,
            title=f"Takvim: {name} — {period}",
            published_at=scheduled_at,
            summary=summary,
            metadata={
                "external_id": external_id,
                "period": period,
                "scheduled_at": scheduled_at.isoformat(),
                "institution": institution,
                "unit": unit,
                "calendar_status": "upcoming",
                "source_endpoint": source_endpoint,
            },
        )


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
