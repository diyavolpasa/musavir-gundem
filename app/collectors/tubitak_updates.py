from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TUBITAK_UPDATES_URL = "https://tubitak.gov.tr/tr/duyuru"
ISTANBUL = ZoneInfo("Europe/Istanbul")


class TubitakPayloadError(ValueError):
    """Raised when TÜBİTAK's official announcements page changes shape."""


class _AnnouncementParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._card: dict[str, str] | None = None
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "div" and "views-row" in classes:
            self._store_card()
            self._card = {}
            return
        if self._card is None:
            return

        if tag not in self._VOID_TAGS:
            if self._field is not None:
                self._field_depth += 1

        if tag == "time" and attributes.get("datetime"):
            self._card["datetime"] = (attributes["datetime"] or "").strip()
        elif "views-field-title" in classes:
            self._card["in_title"] = "1"
        elif "views-field-field-ozet" in classes and self._field is None:
            self._start_field("summary")
        elif (
            tag == "a"
            and self._card.get("in_title") == "1"
            and attributes.get("href")
            and self._field is None
        ):
            self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
            self._start_field("title")

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if self._field is not None:
            self._field_depth -= 1
            if self._field_depth == 0:
                self._card[self._field] = _clean_text(" ".join(self._parts))
                self._field = None
                self._parts = []
        if tag == "div" and self._card.get("in_title") == "1" and self._field is None:
            self._card.pop("in_title", None)
    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []

    def finish(self) -> None:
        self._store_card()
        self._card = None

    def _store_card(self) -> None:
        if self._card is not None and self._card.get("url"):
            self.cards.append(self._card)


class TubitakUpdatesCollector(BaseCollector):
    code = "tubitak"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = TUBITAK_UPDATES_URL,
        max_items: int = 15,
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._max_items = max(1, min(max_items, 30))
        self._included_terms = tuple(
            _normalize_tr(term).strip() for term in included_terms if term.strip()
        )
        self._excluded_title_terms = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._list_url)
            response.raise_for_status()
            return self.parse_html(
                response.text,
                page_url=str(response.url),
                max_items=self._max_items,
                included_terms=self._included_terms,
                excluded_title_terms=self._excluded_title_terms,
            )
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str = TUBITAK_UPDATES_URL,
        max_items: int = 15,
        included_terms: tuple[str, ...] = (),
        excluded_title_terms: tuple[str, ...] = (),
    ) -> list[RawItem]:
        parser = _AnnouncementParser(page_url)
        parser.feed(html)
        parser.finish()
        if not parser.cards:
            raise TubitakPayloadError("TÜBİTAK duyuru kartları bulunamadı")

        required_terms = tuple(
            _normalize_tr(term).strip() for term in included_terms if term.strip()
        )
        exclusions = tuple(
            _normalize_tr(term).strip() for term in excluded_title_terms if term.strip()
        )
        items: list[RawItem] = []
        for card in parser.cards:
            required = ("url", "title", "datetime", "summary")
            if any(not card.get(field) for field in required):
                raise TubitakPayloadError("TÜBİTAK duyurusunda zorunlu alan eksik")
            normalized_title = _normalize_tr(card["title"])
            normalized_content = f"{normalized_title} {_normalize_tr(card['summary'])}"
            if required_terms and not any(term in normalized_content for term in required_terms):
                continue
            if any(term in normalized_title for term in exclusions):
                continue
            parsed_url = urlparse(card["url"])
            hostname = (parsed_url.hostname or "").lower()
            if parsed_url.scheme != "https" or not (
                hostname == "tubitak.gov.tr" or hostname.endswith(".tubitak.gov.tr")
            ):
                raise TubitakPayloadError("TÜBİTAK güvenli olmayan bağlantı döndürdü")
            document_type = cls._document_type(card["title"])
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=cls._parse_datetime(card["datetime"]),
                    summary=f"TÜBİTAK · {cls._document_type_label(document_type)}",
                    metadata={
                        "external_id": unquote(parsed_url.path.rstrip("/").rsplit("/", 1)[-1]),
                        "document_type": document_type,
                        "feed_name": "Duyurular",
                        "source_description": card["summary"],
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 30)):
                break
        return items

    @staticmethod
    def _parse_datetime(value: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise TubitakPayloadError(f"TÜBİTAK tarihi ayrıştırılamadı: {value}") from exc
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=ISTANBUL)
        return parsed.astimezone(ISTANBUL)

    @staticmethod
    def _document_type(title: str) -> str:
        normalized = _normalize_tr(title)
        if "sonuç" in normalized or "sonucl" in normalized:
            return "cagri_sonucu"
        if "bigg" in normalized or "girişim" in normalized:
            return "girisimcilik"
        if "kobi" in normalized or "sanayi" in normalized:
            return "sanayi_kobi"
        if "başvuru" in normalized or "çağrı" in normalized:
            return "destek_cagrisi"
        return "arge_destegi"

    @staticmethod
    def _document_type_label(document_type: str) -> str:
        return {
            "cagri_sonucu": "Çağrı Sonucu",
            "girisimcilik": "Girişimcilik Desteği",
            "sanayi_kobi": "Sanayi ve KOBİ Desteği",
            "destek_cagrisi": "Destek Çağrısı",
        }.get(document_type, "Ar-Ge Desteği")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _normalize_tr(value: str) -> str:
    return value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
