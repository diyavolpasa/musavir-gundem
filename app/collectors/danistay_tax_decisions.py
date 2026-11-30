from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

DANISTAY_ROOT_URL = "https://karararama.danistay.gov.tr/"
DANISTAY_API_URL = "https://bedesten.adalet.gov.tr/emsal-karar/getEmsalKarar"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class DanistayPayloadError(ValueError):
    """Raised when the official decision search response is unavailable or changes."""


class DanistayTaxDecisionsCollector(BaseCollector):
    code = "danistay_vergi"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        root_url: str = DANISTAY_ROOT_URL,
        api_url: str = DANISTAY_API_URL,
        queries: tuple[str, ...] = (
            "vergi usul kanunu",
            "katma değer vergisi",
            "kurumlar vergisi",
            "gelir vergisi",
            "6183",
            "mali müşavir",
        ),
        page_size: int = 30,
        max_items: int = 30,
    ) -> None:
        self._client = client
        self._root_url = root_url.rstrip("/") + "/"
        self._api_url = api_url
        self._queries = tuple(query.strip() for query in queries if query.strip())
        self._page_size = max(1, min(page_size, 100))
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        self._validate_url(self._root_url)
        self._validate_url(self._api_url, allow_adalet=True)
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(35.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        quoted_queries = [f'"{query}"' if " " in query else query for query in self._queries]
        search_data: dict[str, object] = {
            "itemTypeList": ["DANISTAYKARAR"],
            "andKelimeler": [],
            "orKelimeler": quoted_queries,
            "notKelimeler": [],
            "pageSize": self._page_size,
            "sortFieldKod": 2,
            "sortDirection": "DESC",
        }
        try:
            response = client.post(
                self._api_url,
                json={"data": search_data},
                headers={"Origin": self._root_url.rstrip("/"), "Referer": self._root_url},
            )
            response.raise_for_status()
            return self.parse_payload(
                response.json(),
                root_url=self._root_url,
                query_terms=self._queries,
            )[: self._max_items]
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: object,
        *,
        root_url: str = DANISTAY_ROOT_URL,
        query_terms: Sequence[str] = (),
    ) -> list[RawItem]:
        if not isinstance(payload, Mapping):
            raise DanistayPayloadError("Danıştay arama yanıtı nesne değil")
        metadata = payload.get("metadata")
        if isinstance(metadata, Mapping) and metadata.get("FMTY") == "ERROR":
            detail = _clean_text(str(metadata.get("FMTE") or metadata.get("FMC") or ""))
            raise DanistayPayloadError(
                "Danıştay karar arama servisi hata döndürdü"
                + (f": {detail}" if detail else "")
            )
        container = payload.get("data")
        if not isinstance(container, Mapping):
            raise DanistayPayloadError("Danıştay arama yanıtında sonuç bilgisi bulunamadı")
        rows = container.get("emsalKararList")
        if not isinstance(rows, list):
            # Keep old recorded payloads readable while the live collector uses
            # the current Bedesten service shape.
            rows = container.get("data")
        if not isinstance(rows, list):
            raise DanistayPayloadError("Danıştay arama yanıtında karar listesi bulunamadı")

        cls._validate_url(root_url)
        normalized_terms = tuple(_normalize_tr(term) for term in query_terms)
        items: list[RawItem] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise DanistayPayloadError("Danıştay karar kaydı nesne değil")
            decision_id = _clean_text(str(row.get("documentId") or row.get("id") or ""))
            chamber = _clean_text(str(row.get("birimAdi") or row.get("daireKurul") or ""))
            case_number = _clean_text(str(row.get("esasNo") or ""))
            decision_number = _clean_text(str(row.get("kararNo") or ""))
            decision_date = _clean_text(
                str(row.get("kararTarihiStr") or row.get("kararTarihi") or "")
            )
            matched_query = _clean_text(str(row.get("arananKelime") or ""))
            if not all((decision_id, chamber, decision_number, decision_date)):
                raise DanistayPayloadError("Danıştay kararında zorunlu alan eksik")

            normalized_match = _normalize_tr(matched_query.replace('"', ""))
            matches = [term for term in normalized_terms if term in normalized_match]
            params = urlencode({"aranacakKelimeler": ",".join(query_terms)})
            item_url = f"{root_url.rstrip('/')}/karar/{decision_id}?{params}"
            cls._validate_url(item_url)
            number_parts = [f"E.{case_number}" if case_number else "", f"K.{decision_number}"]
            items.append(
                RawItem(
                    url=item_url,
                    title=f"Danıştay {chamber} {', '.join(filter(None, number_parts))}",
                    published_at=cls._parse_date(decision_date),
                    summary=f"Danıştay · {chamber} · Vergi ve muhasebe kararı",
                    metadata={
                        "external_id": decision_id,
                        "document_type": "vergi_yargi_karari",
                        "feed_name": "Danıştay Karar Arama",
                        "chamber": chamber,
                        "case_number": case_number,
                        "decision_number": decision_number,
                        "decision_date": decision_date,
                        "matched_query": matched_query,
                        "matched_terms": matches,
                        "source_endpoint": DANISTAY_API_URL,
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
        try:
            if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
                return datetime.strptime(value, "%d.%m.%Y").replace(tzinfo=ISTANBUL)
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise DanistayPayloadError(f"Danıştay karar tarihi ayrıştırılamadı: {value}") from exc

    @staticmethod
    def _validate_url(value: str, *, allow_adalet: bool = False) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        allowed = hostname == "danistay.gov.tr" or hostname.endswith(".danistay.gov.tr")
        if allow_adalet:
            allowed = allowed or hostname == "adalet.gov.tr" or hostname.endswith(".adalet.gov.tr")
        if parsed.scheme != "https" or not allowed:
            raise DanistayPayloadError("Danıştay güvenli olmayan bağlantı döndürdü")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower().strip()
