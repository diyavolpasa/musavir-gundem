from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TBMM_API_URL = "https://www.tbmm.gov.tr/Yasama/Kanun-Teklifleri-Sonuc-Sayfa"
TBMM_PROPOSALS_URL = "https://www.tbmm.gov.tr/yasama/kanun-teklifleri"
ISTANBUL = ZoneInfo("Europe/Istanbul")
ZERO_UUID = "00000000-0000-0000-0000-000000000000"
DEFAULT_INCLUDED_TERMS = (
    "vergi",
    "kdv",
    "ötv",
    "harç",
    "sosyal sigortalar",
    "genel sağlık sigortası",
    "işsizlik sigortası",
    "sgk",
    "sigorta primi",
    "prim desteği",
    "prim teşviki",
    "muhasebe",
    "mali tatil",
    "mali müşavir",
    "serbest muhasebeci",
    "6183 sayılı",
    "5510 sayılı",
)


class TbmmPayloadError(ValueError):
    """Raised when TBMM's proposal endpoint changes shape."""


class _ProposalFragmentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.segments: list[list[str]] = [[]]
        self.detail_url = ""
        self.pdf_url = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "span" and "line" in classes:
            self.segments.append([])
        if tag != "a":
            return
        href = (attributes.get("href") or "").strip()
        if "/Yasama/KanunTeklifi/" in href:
            self.detail_url = href
        elif href.lower().endswith(".pdf"):
            self.pdf_url = href

    def handle_data(self, data: str) -> None:
        self.segments[-1].append(data)

    def text_segments(self) -> list[str]:
        return [_clean_text(" ".join(parts)) for parts in self.segments]


class TbmmProposalsCollector(BaseCollector):
    code = "tbmm_teklif"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        api_url: str = TBMM_API_URL,
        scan_limit: int = 100,
        max_items: int = 30,
        included_terms: tuple[str, ...] = DEFAULT_INCLUDED_TERMS,
    ) -> None:
        self._client = client
        self._api_url = api_url
        self._scan_limit = max(10, min(scan_limit, 250))
        self._max_items = max(1, min(max_items, 100))
        self._included_terms = tuple(
            _normalize_tr(term) for term in included_terms if term.strip()
        )

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={
                "User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)",
                "Accept": "application/json",
                "Referer": TBMM_PROPOSALS_URL,
            },
        )
        params = {
            "DonemYasamaYili": ZERO_UUID,
            "TaksimNo": 0,
            "TeklifSicil": ZERO_UUID,
            "IlkImzaSahibi": "false",
            "SonDurumu": ZERO_UUID,
            "draw": 1,
            "start": 0,
            "length": self._scan_limit,
        }
        try:
            response = client.get(self._api_url, params=params)
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise TbmmPayloadError("TBMM API geçerli JSON döndürmedi") from exc
            return self.parse_payload(
                payload,
                source_endpoint=str(response.url),
                max_items=self._max_items,
                included_terms=self._included_terms,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_payload(
        cls,
        payload: Any,
        *,
        source_endpoint: str = TBMM_API_URL,
        max_items: int = 30,
        included_terms: tuple[str, ...] = DEFAULT_INCLUDED_TERMS,
    ) -> list[RawItem]:
        if not isinstance(payload, dict):
            raise TbmmPayloadError("TBMM API yanıtı bir nesne değil")
        if not isinstance(payload.get("recordsTotal"), int):
            raise TbmmPayloadError("TBMM API yanıtında toplam kayıt sayısı yok")
        entries = payload.get("data")
        if not isinstance(entries, list):
            raise TbmmPayloadError("TBMM API yanıtında teklif listesi yok")

        normalized_terms = tuple(
            _normalize_tr(term) for term in included_terms if term.strip()
        )
        limit = max(1, min(max_items, 100))
        items: list[RawItem] = []
        for entry in entries:
            item = cls._parse_entry(entry, source_endpoint=source_endpoint)
            searchable = _normalize_tr(f"{item.title} {item.summary or ''}")
            if normalized_terms and not any(term in searchable for term in normalized_terms):
                continue
            items.append(item)
            if len(items) >= limit:
                break
        return list({item.url: item for item in items}.values())

    @classmethod
    def _parse_entry(cls, entry: Any, *, source_endpoint: str) -> RawItem:
        if not isinstance(entry, dict):
            raise TbmmPayloadError("TBMM teklif kaydı nesne değil")
        term = _clean_text(entry.get("donemiVeYasamaYili"))
        proposal_no = _clean_text(entry.get("esasNo"))
        date_value = _clean_text(entry.get("baskanligaGelisTarihi"))
        fragment = entry.get("onergeninOzeti")
        if not term or not proposal_no or not date_value or not isinstance(fragment, str):
            raise TbmmPayloadError("TBMM teklif kaydında zorunlu alan eksik")

        parser = _ProposalFragmentParser()
        parser.feed(fragment)
        segments = parser.text_segments()
        if len(segments) < 3 or not parser.detail_url:
            raise TbmmPayloadError("TBMM teklif özeti beklenen yapıda değil")
        sponsor, title = segments[0], segments[1]
        summary = segments[2]
        status_text = " ".join(segments[2:])
        status_match = re.search(
            r"Son Durumu\s*:\s*([^\n]+?)(?:\s+Metni|\s+Diğer|$)",
            status_text,
        )
        status = _clean_text(status_match.group(1)) if status_match else ""
        summary = _clean_text(re.split(r"Son Durumu\s*:", summary, maxsplit=1)[0])
        if not sponsor or not title or not summary or not status:
            raise TbmmPayloadError("TBMM teklif özetinde zorunlu alan eksik")

        try:
            published_at = datetime.strptime(date_value, "%d/%m/%Y").replace(tzinfo=ISTANBUL)
        except ValueError as exc:
            raise TbmmPayloadError(f"TBMM teklif tarihi ayrıştırılamadı: {date_value}") from exc

        public_url = urljoin(TBMM_PROPOSALS_URL, parser.detail_url)
        if not cls._is_safe_tbmm_url(public_url):
            raise TbmmPayloadError("TBMM güvenli olmayan teklif bağlantısı döndürdü")
        pdf_url = urljoin(TBMM_PROPOSALS_URL, parser.pdf_url) if parser.pdf_url else ""
        if pdf_url and not cls._is_safe_tbmm_url(pdf_url):
            raise TbmmPayloadError("TBMM güvenli olmayan teklif metni bağlantısı döndürdü")

        external_id = urlparse(public_url).path.rstrip("/").rsplit("/", 1)[-1]
        return RawItem(
            url=public_url,
            title=title,
            published_at=published_at,
            summary=summary,
            metadata={
                "external_id": external_id,
                "proposal_no": proposal_no,
                "parliamentary_term": term,
                "status": status,
                "sponsor": sponsor,
                "pdf_url": pdf_url,
                "feed_name": "TBMM Kanun Teklifleri",
                "source_endpoint": source_endpoint,
            },
        )

    @staticmethod
    def _is_safe_tbmm_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "tbmm.gov.tr" or hostname.endswith(".tbmm.gov.tr")
        )


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
