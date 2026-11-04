from __future__ import annotations

import html as html_module
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

AYM_SEARCH_API = (
    "https://normkararlarbilgibankasi.anayasa.gov.tr/api/core/public/search"
)
AYM_ROOT_URL = "https://normkararlarbilgibankasi.anayasa.gov.tr/"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class AymPayloadError(ValueError):
    """Raised when the Constitutional Court search response changes shape."""


class AymNormDecisionsCollector(BaseCollector):
    code = "aym_norm"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = AYM_SEARCH_API,
        root_url: str = AYM_ROOT_URL,
        queries: tuple[str, ...] = ("vergi", "harç", "6183", "muhasebe"),
        included_terms: tuple[str, ...] = (),
        page_size: int = 20,
        max_items: int = 30,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._root_url = root_url
        self._queries = tuple(query.strip() for query in queries if query.strip())
        self._included_terms = _normalized_terms(included_terms)
        self._page_size = max(1, min(page_size, 50))
        self._max_items = max(1, min(max_items, 100))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        items: list[RawItem] = []
        try:
            for query in self._queries:
                response = client.post(
                    self._api_url,
                    json={
                        "kararTipi": "NormDenetimi",
                        "query": query,
                        "page": 1,
                        "size": self._page_size,
                        "sort": "yayinTarihi",
                        "order": "desc",
                    },
                )
                response.raise_for_status()
                items.extend(
                    self.parse_payload(
                        response.json(),
                        query=query,
                        api_url=str(response.url),
                        root_url=self._root_url,
                        included_terms=self._included_terms,
                    )
                )
        finally:
            if owns_client:
                client.close()

        unique_items = {item.url: item for item in items}
        return sorted(
            unique_items.values(),
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )[: self._max_items]

    @classmethod
    def parse_payload(
        cls,
        payload: object,
        *,
        query: str,
        api_url: str = AYM_SEARCH_API,
        root_url: str = AYM_ROOT_URL,
        included_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        if not isinstance(payload, Mapping):
            raise AymPayloadError("AYM arama yanıtı nesne değil")
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise AymPayloadError("AYM arama yanıtında karar listesi bulunamadı")

        required_terms = _normalized_terms(included_terms)
        items: list[RawItem] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise AymPayloadError("AYM karar kaydı nesne değil")
            if row.get("kararTipi") != "NormDenetimi":
                continue

            decision_id = _clean_text(str(row.get("id") or ""))
            decision_no = _clean_text(str(row.get("kararNo") or ""))
            case_no = _clean_text(str(row.get("esasNo") or ""))
            decision_date = _clean_text(str(row.get("kararTarihi") or ""))
            published_at = _clean_text(str(row.get("yayinTarihi") or ""))
            subject = cls._plain_text(str(row.get("kararKonusu") or ""))
            if any(
                not value
                for value in (
                    decision_id,
                    decision_no,
                    case_no,
                    decision_date,
                    published_at,
                    subject,
                )
            ):
                raise AymPayloadError("AYM kararında zorunlu alan eksik")

            normalized_subject = _normalize_tr(subject)
            matched_terms = tuple(
                term for term in required_terms if term in normalized_subject
            )
            if required_terms and not matched_terms:
                continue

            item_url = cls._decision_url(root_url, decision_no)
            cls._validate_url(item_url)
            result = _clean_text(str(row.get("kararTuruDosyaSonucuLabel") or ""))
            document_type = cls._document_type(normalized_subject)
            items.append(
                RawItem(
                    url=item_url,
                    title=f"AYM E.{case_no}, K.{decision_no} Sayılı Karar",
                    published_at=cls._parse_datetime(published_at),
                    summary=cls._summary(result, document_type),
                    metadata={
                        "external_id": decision_id,
                        "document_type": document_type,
                        "feed_name": "Norm Denetimi Kararları",
                        "case_number": case_no,
                        "decision_number": decision_no,
                        "decision_date": decision_date,
                        "official_gazette_date": row.get("resmiGazeteTarihi"),
                        "official_gazette_number": row.get("resmiGazeteSayisi"),
                        "decision_result": result,
                        "matched_terms": list(matched_terms),
                        "matched_query": query,
                        "source_description": subject,
                        "source_endpoint": api_url,
                    },
                )
            )
        return items

    @staticmethod
    def _plain_text(value: str) -> str:
        without_tags = re.sub(r"<[^>]+>", " ", value)
        return _clean_text(html_module.unescape(without_tags))

    @staticmethod
    def _decision_url(root_url: str, decision_no: str) -> str:
        match = re.fullmatch(r"(\d{4})/(\d+)", decision_no)
        if match is None:
            raise AymPayloadError(f"AYM karar numarası geçersiz: {decision_no}")
        year, number = match.groups()
        return f"{root_url.rstrip('/')}/ND/{quote(year)}/{quote(number)}"

    @staticmethod
    def _validate_url(value: str) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (
            hostname == "anayasa.gov.tr" or hostname.endswith(".anayasa.gov.tr")
        ):
            raise AymPayloadError("AYM güvenli olmayan bağlantı döndürdü")

    @staticmethod
    def _parse_datetime(value: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise AymPayloadError(f"AYM yayın tarihi ayrıştırılamadı: {value}") from exc
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=ISTANBUL)
        return parsed.astimezone(ISTANBUL)

    @staticmethod
    def _document_type(normalized_subject: str) -> str:
        if "katma değer verg" in normalized_subject or "kdv" in normalized_subject:
            return "kdv"
        if "özel tüketim verg" in normalized_subject or "ötv" in normalized_subject:
            return "otv"
        if "vergi usul" in normalized_subject or "vergi ceza" in normalized_subject:
            return "vergi_usul_ceza"
        if "gelir verg" in normalized_subject or "kurumlar verg" in normalized_subject:
            return "gelir_kurumlar_vergisi"
        if "sosyal sigorta" in normalized_subject or "sigorta primi" in normalized_subject:
            return "sgk_primi"
        if "harçlar kanunu" in normalized_subject:
            return "harc"
        if "muhasebe" in normalized_subject or "mali müşavir" in normalized_subject:
            return "muhasebe_meslek"
        if "6183" in normalized_subject or "amme alacak" in normalized_subject:
            return "kamu_alacagi"
        return "vergi_mali_yukumluluk"

    @staticmethod
    def _summary(result: str, document_type: str) -> str:
        label = {
            "kdv": "KDV",
            "otv": "ÖTV",
            "vergi_usul_ceza": "Vergi Usul ve Cezaları",
            "gelir_kurumlar_vergisi": "Gelir/Kurumlar Vergisi",
            "sgk_primi": "SGK Primi",
            "harc": "Harç",
            "muhasebe_meslek": "Muhasebe ve Meslek Mevzuatı",
            "kamu_alacagi": "Kamu Alacağı",
        }.get(document_type, "Vergi ve Mali Yükümlülük")
        return f"AYM Norm Denetimi · {label}" + (f" · {result}" if result else "")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()


def _normalized_terms(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_normalize_tr(value).strip() for value in values if value.strip())
