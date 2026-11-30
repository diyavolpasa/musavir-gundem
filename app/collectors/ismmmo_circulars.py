from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import ParseResult, unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

ISMMMO_LANDING_URL = "https://ismmmo.org.tr/mevzuat"
ISTANBUL = ZoneInfo("Europe/Istanbul")
CIRCULAR_PATTERN = re.compile(
    r"^(\d{2}\.\d{2}\.\d{4})\s*/\s*([\w-]+)\s*--\s*(.+)$",
    flags=re.DOTALL,
)


class IsmmmoPayloadError(ValueError):
    """Raised when İSMMMO's official circular pages change shape."""


class _LinkTextParser(HTMLParser):
    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.links: list[tuple[str, str]] = []
        self._url: str | None = None
        self._depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if self._url is None and tag == "a" and attributes.get("href"):
            self._url = urljoin(self.page_url, (attributes["href"] or "").strip())
            self._depth = 1
            self._parts = []
        elif self._url is not None and tag not in {"br", "img", "input", "meta"}:
            self._depth += 1

    def handle_endtag(self, _tag: str) -> None:
        if self._url is None:
            return
        self._depth -= 1
        if self._depth == 0:
            self.links.append((self._url, _clean_text(" ".join(self._parts))))
            self._url = None
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._url is not None:
            self._parts.append(data)


class IsmmmoCircularsCollector(BaseCollector):
    code = "ismmmo"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        landing_url: str = ISMMMO_LANDING_URL,
        max_items: int = 20,
    ) -> None:
        self._client = client
        self._landing_url = landing_url
        self._max_items = max(1, min(max_items, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            landing_response = client.get(self._landing_url)
            landing_response.raise_for_status()
            archive_url = self.find_current_archive(
                landing_response.text,
                page_url=str(landing_response.url),
            )
            archive_response = client.get(archive_url)
            archive_response.raise_for_status()
            return self.parse_archive(
                archive_response.text,
                page_url=str(archive_response.url),
                max_items=self._max_items,
            )
        finally:
            if owns_client:
                client.close()

    @staticmethod
    def find_current_archive(html: str, *, page_url: str = ISMMMO_LANDING_URL) -> str:
        parser = _LinkTextParser(page_url)
        parser.feed(html)
        for url, _text in parser.links:
            parsed = urlparse(url)
            if (
                parsed.scheme == "https"
                and _is_ismmmo_host(parsed.hostname)
                and re.search(r"/Yayin/\d{4}-Mevzuat-Sirkulerleri--\d+", parsed.path, re.I)
            ):
                return url
        raise IsmmmoPayloadError("İSMMMO güncel mevzuat sirküleri arşivi bulunamadı")

    @classmethod
    def parse_archive(
        cls,
        html: str,
        *,
        page_url: str,
        max_items: int = 20,
    ) -> list[RawItem]:
        parser = _LinkTextParser(page_url)
        parser.feed(html)
        items: list[RawItem] = []
        for url, text in parser.links:
            parsed = urlparse(url)
            if not cls._is_safe_pdf(parsed):
                continue
            match = CIRCULAR_PATTERN.match(text)
            if match is None:
                raise IsmmmoPayloadError("İSMMMO sirküler kaydının tarih/numara yapısı değişti")
            date_value, sequence, subject = match.groups()
            try:
                published_at = datetime.strptime(date_value, "%d.%m.%Y").replace(
                    tzinfo=ISTANBUL
                )
            except ValueError as exc:
                raise IsmmmoPayloadError(
                    f"İSMMMO sirküler tarihi ayrıştırılamadı: {date_value}"
                ) from exc
            items.append(
                RawItem(
                    url=url,
                    title=f"Mevzuat Sirküleri {sequence}: {_clean_text(subject)}",
                    published_at=published_at,
                    summary=f"İSMMMO · Mevzuat Sirküleri {sequence}",
                    metadata={
                        "external_id": sequence,
                        "feed_name": "Mevzuat Sirkülerleri",
                        "source_endpoint": page_url,
                    },
                )
            )
            if len(items) >= max(1, min(max_items, 50)):
                break
        if not items:
            raise IsmmmoPayloadError("İSMMMO sirküler kayıtları bulunamadı")
        return items

    @staticmethod
    def _is_safe_pdf(parsed: ParseResult) -> bool:
        hostname = ((parsed.hostname or "").lower())
        path = unquote(parsed.path).lower()
        return (
            parsed.scheme == "https"
            and path.endswith(".pdf")
            and (
                (
                    hostname == "archive.ismmmo.org.tr"
                    and "/yayinlar/mevzuatsirkulerleri/" in path
                )
                or (
                    hostname in {"ismmmo.org.tr", "www.ismmmo.org.tr"}
                    and "/mevzuatsirkulerleri/" in path
                )
            )
        )


def _is_ismmmo_host(hostname: str | None) -> bool:
    normalized = (hostname or "").lower()
    return normalized == "ismmmo.org.tr" or normalized.endswith(".ismmmo.org.tr")


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
