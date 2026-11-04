from __future__ import annotations

import html as html_module
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

SANAYI_ANNOUNCEMENTS_API = "https://api.sanayi.gov.tr/api/Duyuru/GetDuyurular"
SANAYI_ROOT_URL = "https://www.sanayi.gov.tr/"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class SanayiPayloadError(ValueError):
    """Raised when the ministry announcement API changes shape."""


class SanayiIncentivesCollector(BaseCollector):
    code = "sanayi_tesvik"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = SANAYI_ANNOUNCEMENTS_API,
        root_url: str = SANAYI_ROOT_URL,
        units: tuple[tuple[str, str, str], ...] = (
            ("tuys", "14a09761d390", "Teşvik Uygulama ve Yabancı Sermaye"),
            ("atgm", "c65cca912af6", "Ar-Ge Teşvikleri"),
        ),
        page_size: int = 20,
        max_items: int = 30,
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._root_url = root_url
        self._units = units
        self._page_size = max(1, min(page_size, 50))
        self._max_items = max(1, min(max_items, 100))
        self._included_terms = _normalized_terms(included_terms)
        self._excluded_title_terms = _normalized_terms(excluded_title_terms)

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        items: list[RawItem] = []
        try:
            for unit_code, unit_id, unit_name in self._units:
                response = client.get(
                    self._api_url,
                    params={
                        "adet": self._page_size,
                        "sayfa": 1,
                        "yayinSekli": 0,
                        "birimKodu": unit_code,
                    },
                )
                response.raise_for_status()
                items.extend(
                    self.parse_payload(
                        response.json(),
                        unit_code=unit_code,
                        unit_id=unit_id,
                        unit_name=unit_name,
                        api_url=str(response.url),
                        root_url=self._root_url,
                        included_terms=self._included_terms,
                        excluded_title_terms=self._excluded_title_terms,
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
        unit_code: str,
        unit_id: str,
        unit_name: str,
        api_url: str = SANAYI_ANNOUNCEMENTS_API,
        root_url: str = SANAYI_ROOT_URL,
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        if not isinstance(payload, list):
            raise SanayiPayloadError("Sanayi Bakanlığı duyuru yanıtı liste değil")

        required_terms = _normalized_terms(included_terms)
        exclusions = _normalized_terms(excluded_title_terms)
        items: list[RawItem] = []
        for row in payload:
            if not isinstance(row, Mapping):
                raise SanayiPayloadError("Sanayi Bakanlığı duyuru kaydı nesne değil")

            item_type = row.get("type")
            if item_type not in {1, 2, 3}:
                continue
            title = _clean_text(str(row.get("text") or ""))
            date_value = _clean_text(str(row.get("date") or ""))
            external_id = _clean_text(str(row.get("did") or ""))
            if not title or not date_value or not external_id:
                raise SanayiPayloadError("Sanayi Bakanlığı duyurusunda zorunlu alan eksik")

            normalized_title = _normalize_tr(title)
            if any(term in normalized_title for term in exclusions):
                continue
            body = cls._body_text(row.get("pageContent"))
            normalized_content = _normalize_tr(f"{title} {body}")
            matched_terms = tuple(term for term in required_terms if term in normalized_content)
            if required_terms and not matched_terms:
                continue

            item_url = cls._item_url(
                row,
                unit_id=unit_id,
                external_id=external_id,
                root_url=root_url,
            )
            cls._validate_url(item_url)
            document_type = cls._document_type(title, body)
            items.append(
                RawItem(
                    url=item_url,
                    title=title,
                    published_at=cls._parse_date(date_value),
                    summary=(
                        "Sanayi ve Teknoloji Bakanlığı · "
                        f"{cls._document_type_label(document_type)}"
                    ),
                    metadata={
                        "external_id": external_id,
                        "document_type": document_type,
                        "feed_name": unit_name,
                        "unit_code": unit_code,
                        "matched_terms": list(matched_terms),
                        "source_description": body,
                        "source_endpoint": api_url,
                    },
                )
            )
        return items

    @staticmethod
    def _body_text(page_content: object) -> str:
        if not isinstance(page_content, Mapping):
            return ""
        raw_body = str(page_content.get("body") or "")
        without_tags = re.sub(r"<[^>]+>", " ", raw_body)
        return _clean_text(html_module.unescape(without_tags))

    @staticmethod
    def _item_url(
        row: Mapping[object, object],
        *,
        unit_id: str,
        external_id: str,
        root_url: str,
    ) -> str:
        item_type = row.get("type")
        if item_type in {2, 3}:
            file_name = _clean_text(str(row.get("fileName") or ""))
            if not file_name or file_name == "-":
                raise SanayiPayloadError("Sanayi Bakanlığı dosya bağlantısı eksik")
            return urljoin(root_url, file_name)
        return urljoin(root_url, f"merkez-birimi/{unit_id}/duyurular/{external_id}")

    @staticmethod
    def _validate_url(value: str) -> None:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (
            hostname == "sanayi.gov.tr" or hostname.endswith(".sanayi.gov.tr")
        ):
            raise SanayiPayloadError("Sanayi Bakanlığı güvenli olmayan bağlantı döndürdü")

    @staticmethod
    def _parse_date(value: str) -> datetime:
        try:
            return datetime.strptime(value, "%d.%m.%Y").replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise SanayiPayloadError(
                f"Sanayi Bakanlığı tarihi ayrıştırılamadı: {value}"
            ) from exc

    @staticmethod
    def _document_type(title: str, body: str) -> str:
        normalized = _normalize_tr(f"{title} {body}")
        if "kdv" in normalized or "vergi" in normalized or "istisna" in normalized:
            return "vergi_tesviki"
        if "ar-ge" in normalized or "arge" in normalized or "tasarım merkez" in normalized:
            return "arge_tesviki"
        if "finansman" in normalized or "kredi" in normalized or "geri ödeme" in normalized:
            return "finansman_destegi"
        if "yatırım teşvik" in normalized or "devlet yardımları" in normalized:
            return "yatirim_tesviki"
        if "destek program" in normalized or "çağrı" in normalized:
            return "destek_programi"
        return "tesvik_duyurusu"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "vergi_tesviki": "Vergi Teşviki",
            "arge_tesviki": "Ar-Ge ve Tasarım Teşviki",
            "finansman_destegi": "Finansman Desteği",
            "yatirim_tesviki": "Yatırım Teşviki",
            "destek_programi": "Destek Programı",
        }.get(document_type, "Teşvik Duyurusu")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()


def _normalized_terms(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_normalize_tr(value).strip() for value in values if value.strip())
