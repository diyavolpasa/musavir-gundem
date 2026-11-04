from __future__ import annotations

from datetime import date, datetime, time
from typing import Any
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TCMB_TODAY_XML_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
TCMB_ARCHIVE_ROOT = "https://www.tcmb.gov.tr/kurlar"
ISTANBUL = ZoneInfo("Europe/Istanbul")
SUMMARY_CURRENCIES = ("USD", "EUR", "GBP")


class TcmbExchangeRatePayloadError(ValueError):
    """Raised when TCMB's daily exchange-rate XML is invalid or stale."""


class TcmbExchangeRateCollector(BaseCollector):
    code = "tcmb_kur"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        xml_url: str = TCMB_TODAY_XML_URL,
        max_stale_days: int = 10,
    ) -> None:
        self._client = client
        self._xml_url = xml_url
        self._max_stale_days = max(1, max_stale_days)

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._xml_url)
            response.raise_for_status()
            return [
                self.parse_xml(
                    response.content,
                    source_endpoint=str(response.url),
                    retrieved_at=datetime.now(ISTANBUL),
                    max_stale_days=self._max_stale_days,
                )
            ]
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_xml(
        cls,
        content: bytes | str,
        *,
        source_endpoint: str = TCMB_TODAY_XML_URL,
        retrieved_at: datetime | None = None,
        max_stale_days: int = 10,
    ) -> RawItem:
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise TcmbExchangeRatePayloadError("TCMB kur XML'i ayrıştırılamadı") from exc
        if root.tag != "Tarih_Date":
            raise TcmbExchangeRatePayloadError("TCMB kur XML kök elemanı değişti")

        bulletin_date = cls._parse_bulletin_date(root.attrib.get("Tarih"))
        now = retrieved_at or datetime.now(ISTANBUL)
        local_today = now.astimezone(ISTANBUL).date() if now.tzinfo else now.date()
        age_days = (local_today - bulletin_date).days
        if age_days < 0:
            raise TcmbExchangeRatePayloadError("TCMB kur bülteni gelecekte bir tarih içeriyor")
        if age_days > max_stale_days:
            raise TcmbExchangeRatePayloadError(
                f"TCMB kur bülteni güncel değil: {bulletin_date:%d.%m.%Y}"
            )

        rates: dict[str, dict[str, Any]] = {}
        for currency in root.findall("Currency"):
            code = (currency.attrib.get("CurrencyCode") or currency.attrib.get("Kod") or "")
            code = code.strip().upper()
            if not code:
                raise TcmbExchangeRatePayloadError("TCMB kur kaydında para birimi kodu eksik")
            unit_text = cls._node_text(currency, "Unit")
            try:
                unit = int(unit_text)
            except ValueError as exc:
                raise TcmbExchangeRatePayloadError(
                    f"TCMB {code} kaydında birim geçersiz: {unit_text}"
                ) from exc
            if unit < 1:
                raise TcmbExchangeRatePayloadError(f"TCMB {code} kaydında birim sıfır")
            rates[code] = {
                "name": cls._node_text(currency, "Isim"),
                "unit": unit,
                "forex_buying": cls._optional_node_text(currency, "ForexBuying"),
                "forex_selling": cls._optional_node_text(currency, "ForexSelling"),
                "banknote_buying": cls._optional_node_text(currency, "BanknoteBuying"),
                "banknote_selling": cls._optional_node_text(currency, "BanknoteSelling"),
            }

        missing = [
            code
            for code in SUMMARY_CURRENCIES
            if code not in rates
            or not rates[code]["forex_buying"]
            or not rates[code]["forex_selling"]
        ]
        if missing:
            raise TcmbExchangeRatePayloadError(
                f"TCMB kur XML'inde temel para birimleri eksik: {', '.join(missing)}"
            )

        archive_url = cls._archive_url(bulletin_date)
        published_at = datetime.combine(bulletin_date, time(15, 30), tzinfo=ISTANBUL)
        bulletin_no = (root.attrib.get("Bulten_No") or "").strip()
        return RawItem(
            url=archive_url,
            title=f"TCMB Gösterge Kurları — {bulletin_date:%d.%m.%Y}",
            published_at=published_at,
            summary=cls._summary(rates),
            metadata={
                "external_id": bulletin_no or bulletin_date.isoformat(),
                "bulletin_date": bulletin_date.isoformat(),
                "bulletin_no": bulletin_no,
                "rates": rates,
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _parse_bulletin_date(value: str | None) -> date:
        try:
            return datetime.strptime((value or "").strip(), "%d.%m.%Y").date()
        except ValueError as exc:
            raise TcmbExchangeRatePayloadError("TCMB kur bülten tarihi geçersiz") from exc

    @staticmethod
    def _node_text(element: ElementTree.Element, name: str) -> str:
        node = element.find(name)
        value = "" if node is None or node.text is None else node.text.strip()
        if not value:
            raise TcmbExchangeRatePayloadError(f"TCMB kur XML'inde {name} alanı eksik")
        return value

    @staticmethod
    def _optional_node_text(element: ElementTree.Element, name: str) -> str | None:
        node = element.find(name)
        if node is None or node.text is None:
            return None
        return node.text.strip() or None

    @staticmethod
    def _archive_url(bulletin_date: date) -> str:
        return (
            f"{TCMB_ARCHIVE_ROOT}/{bulletin_date:%Y%m}/"
            f"{bulletin_date:%d%m%Y}.xml"
        )

    @staticmethod
    def _summary(rates: dict[str, dict[str, Any]]) -> str:
        parts = []
        for code in SUMMARY_CURRENCIES:
            rate = rates[code]
            unit_label = f"{rate['unit']} {code}" if rate["unit"] != 1 else code
            parts.append(
                f"{unit_label} {rate['forex_buying']} alış / "
                f"{rate['forex_selling']} satış"
            )
        return "TCMB döviz kurları: " + "; ".join(parts) + "."
