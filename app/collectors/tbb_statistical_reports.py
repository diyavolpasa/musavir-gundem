from __future__ import annotations

import calendar
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TBB_REPORTS_URL = "https://www.tbb.org.tr/istatistiki-raporlar/search"
ISTANBUL = ZoneInfo("Europe/Istanbul")
_MONTHS = {
    "ocak": 1,
    "şubat": 2,
    "mart": 3,
    "nisan": 4,
    "mayıs": 5,
    "haziran": 6,
    "temmuz": 7,
    "ağustos": 8,
    "eylül": 9,
    "ekim": 10,
    "kasım": 11,
    "aralık": 12,
}
_PERIOD = re.compile(
    r"^(?P<year>20\d{2})\s+(?P<period>"
    + "|".join((*_MONTHS, "yıllık"))
    + r")\s*[-–—]\s*(?P<name>.+)$",
    re.IGNORECASE,
)
_REPORT_PATH = re.compile(r"^/istatistiki-raporlar/(?P<slug>[^/?#]+)$")
_DOWNLOAD_PATH = re.compile(
    r"^/download/node/(?P<node_id>\d+)/field_[^/?#]+/(?P<file_id>\d+)$"
)
_DATA_LIST_PATH = re.compile(r"^/istatistiki-raporlar-liste/(?P<report_id>\d+)$")


class TbbPayloadError(ValueError):
    """Raised when the TBB report listing no longer matches its schema."""


class TbbStatisticalReportsCollector(BaseCollector):
    code = "tbb_istatistik"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        list_url: str = TBB_REPORTS_URL,
        initial_backfill: bool = False,
        backfill_days: int = 365,
        regular_pages: int = 2,
        backfill_max_pages: int = 20,
        old_page_stop: int = 2,
        max_items: int = 200,
        backfill_version: int = 1,
        enrich_details: bool = True,
        now: datetime | None = None,
    ) -> None:
        self._client = client
        self._list_url = list_url
        self._initial_backfill = initial_backfill
        self._backfill_days = max(1, min(backfill_days, 730))
        self._regular_pages = max(1, min(regular_pages, 5))
        self._backfill_max_pages = max(1, min(backfill_max_pages, 50))
        self._old_page_stop = max(1, min(old_page_stop, 5))
        self._max_items = max(1, min(max_items, 500))
        self._backfill_version = max(1, backfill_version)
        self._enrich_details = enrich_details
        self._now = now

    def fetch(self) -> list[RawItem]:
        if not self._is_safe_tbb_url(self._list_url):
            raise TbbPayloadError("TBB liste bağlantısı güvenli alan adında değil")
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/141 Safari/537.36 "
                    "MusavirGundem/0.12"
                ),
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        try:
            return self._fetch_pages(client)
        finally:
            if owns_client:
                client.close()

    def _fetch_pages(self, client: httpx.Client) -> list[RawItem]:
        page_limit = (
            self._backfill_max_pages if self._initial_backfill else self._regular_pages
        )
        cutoff = self._today() - timedelta(days=self._backfill_days)
        old_pages = 0
        results: dict[str, RawItem] = {}

        for page_number in range(page_limit):
            response = client.get(self._page_url(page_number))
            response.raise_for_status()
            page_items, has_next = self.parse_page(
                response.text,
                source_endpoint=str(response.url),
                require_items=page_number == 0,
            )
            if not page_items:
                break

            if self._initial_backfill:
                old_pages = (
                    old_pages + 1
                    if all(self._item_date(item) < cutoff for item in page_items)
                    else 0
                )
                page_items = [
                    item for item in page_items if self._item_date(item) >= cutoff
                ]

            if self._enrich_details:
                page_items = [self._enrich_item(client, item) for item in page_items]

            for item in page_items:
                if self._initial_backfill:
                    item = replace(
                        item,
                        metadata={
                            **item.metadata,
                            "initial_backfill_completed": True,
                            "initial_backfill_version": self._backfill_version,
                        },
                    )
                results[item.url] = item
            if len(results) >= self._max_items:
                break
            if self._initial_backfill and old_pages >= self._old_page_stop:
                break
            if not has_next:
                break

        return sorted(
            results.values(),
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=ISTANBUL),
            reverse=True,
        )[: self._max_items]

    def _enrich_item(self, client: httpx.Client, item: RawItem) -> RawItem:
        try:
            response = client.get(item.url)
            response.raise_for_status()
            attachments, data_links = self._parse_detail_resources(
                response.text, source_url=str(response.url)
            )
        except (httpx.HTTPError, TbbPayloadError) as exc:
            return replace(
                item,
                metadata={**item.metadata, "detail_error": str(exc)[:300]},
            )
        return replace(
            item,
            metadata={
                **item.metadata,
                "attachments": attachments,
                "attachment_count": len(attachments),
                "data_links": data_links,
                "detail_source": str(response.url),
            },
        )

    @classmethod
    def parse_detail(
        cls,
        html: str,
        *,
        source_url: str,
    ) -> list[dict[str, str]]:
        attachments, _data_links = cls._parse_detail_resources(
            html, source_url=source_url
        )
        return attachments

    @classmethod
    def _parse_detail_resources(
        cls,
        html: str,
        *,
        source_url: str,
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        if not cls._is_safe_tbb_url(source_url):
            raise TbbPayloadError("TBB rapor detay bağlantısı güvenli alan adında değil")
        parser = _TbbAttachmentParser()
        parser.feed(html)
        parser.close()
        attachments: dict[str, dict[str, str]] = {}
        for href, title, mime_type in parser.attachments:
            public_url = urljoin(source_url, href)
            path_match = _DOWNLOAD_PATH.fullmatch(urlparse(public_url).path)
            if path_match is None or not cls._is_safe_tbb_url(public_url):
                continue
            filename = _clean_text(title)
            extension = filename.rsplit(".", 1)[-1].upper() if "." in filename else "DOSYA"
            attachments[public_url] = {
                "url": public_url,
                "title": filename.rsplit(".", 1)[0] if "." in filename else filename,
                "format": extension,
                "mime_type": mime_type,
                "file_id": path_match.group("file_id"),
            }
        data_links: dict[str, dict[str, str]] = {}
        for href, title in parser.data_links:
            public_url = urljoin(source_url, href)
            path_match = _DATA_LIST_PATH.fullmatch(urlparse(public_url).path)
            if path_match is None or not cls._is_safe_tbb_url(public_url):
                continue
            data_links[public_url] = {
                "url": public_url,
                "title": _clean_text(title),
                "kind": "interactive_table",
                "report_id": path_match.group("report_id"),
            }
        return list(attachments.values()), list(data_links.values())

    @classmethod
    def parse_page(
        cls,
        html: str,
        *,
        source_endpoint: str = TBB_REPORTS_URL,
        require_items: bool = True,
    ) -> tuple[list[RawItem], bool]:
        parser = _TbbReportParser()
        parser.feed(html)
        parser.close()
        items: dict[str, RawItem] = {}
        for href, title in parser.report_links:
            item = cls._parse_link(href, title, source_endpoint=source_endpoint)
            if item is not None:
                items[item.url] = item
        if require_items and not items:
            raise TbbPayloadError("TBB istatistik sayfasında tanınan rapor bulunamadı")
        return list(items.values()), parser.has_next

    @classmethod
    def _parse_link(
        cls, href: str, title: str, *, source_endpoint: str
    ) -> RawItem | None:
        match = _PERIOD.match(_clean_text(title))
        public_url = urljoin(TBB_REPORTS_URL, href)
        path_match = _REPORT_PATH.fullmatch(urlparse(public_url).path)
        if match is None or path_match is None or not cls._is_safe_tbb_url(public_url):
            return None

        year = int(match.group("year"))
        period = match.group("period")
        normalized_period = period.casefold()
        if normalized_period == "yıllık":
            month = 12
            day = 31
        else:
            month = _MONTHS[normalized_period]
            day = calendar.monthrange(year, month)[1]
        period_date = date(year, month, day)
        published_at = datetime(year, month, day, 12, tzinfo=ISTANBUL)
        report_name = _clean_text(match.group("name"))
        period_label = f"{year} {period}"
        return RawItem(
            url=public_url,
            title=_clean_text(title),
            published_at=published_at,
            summary=f"TBB, {report_name} verisini {period_label} dönemi için yayımladı.",
            metadata={
                "external_id": path_match.group("slug"),
                "period": period_label,
                "period_date": period_date.isoformat(),
                "report_name": report_name,
                "report_type": _report_type(report_name),
                "date_kind": "report_period",
                "document_type": "tbb_istatistiki_rapor",
                "feed_name": "TBB İstatistiki Raporlar",
                "source_endpoint": source_endpoint,
            },
        )

    def _page_url(self, page_number: int) -> str:
        parts = urlsplit(self._list_url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if page_number:
            query["page"] = str(page_number)
        else:
            query.pop("page", None)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))

    def _today(self) -> date:
        current = self._now or datetime.now(ISTANBUL)
        if current.tzinfo is None:
            current = current.replace(tzinfo=ISTANBUL)
        return current.astimezone(ISTANBUL).date()

    @staticmethod
    def _item_date(item: RawItem) -> date:
        assert item.published_at is not None
        return item.published_at.astimezone(ISTANBUL).date()

    @staticmethod
    def _is_safe_tbb_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "tbb.org.tr" or hostname.endswith(".tbb.org.tr")
        )


class _TbbReportParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.report_links: list[tuple[str, str]] = []
        self.has_next = False
        self._href: str | None = None
        self._depth = 0
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "a":
            href = attributes.get("href") or ""
            classes = (attributes.get("class") or "").split()
            if "node-title" in classes and _REPORT_PATH.fullmatch(urlparse(href).path):
                self._href = href
                self._depth = 1
                self._text = []
            page = dict(parse_qsl(urlparse(href).query)).get("page")
            if page and page.isdigit():
                self.has_next = True
        elif self._href is not None:
            self._depth += 1

    def handle_endtag(self, tag: str) -> None:
        if self._href is None:
            return
        self._depth -= 1
        if self._depth == 0:
            title = _clean_text("".join(self._text))
            if title:
                self.report_links.append((self._href, title))
            self._href = None
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)


class _TbbAttachmentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.attachments: list[tuple[str, str, str]] = []
        self.data_links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        href = attributes.get("href") or ""
        title = attributes.get("title") or ""
        mime_type = attributes.get("type") or "application/octet-stream"
        if _DOWNLOAD_PATH.fullmatch(urlparse(href).path) and title:
            self.attachments.append((href, title, mime_type))
        elif _DATA_LIST_PATH.fullmatch(urlparse(href).path):
            label = attributes.get("aria-label") or "TBB veri tablosu"
            self.data_links.append((href, label))


def _report_type(report_name: str) -> str:
    normalized = report_name.casefold()
    groups = (
        (("finansal tablo", "banka bilgileri", "grup bilgileri"), "Banka ve sektör"),
        (("çağrı merkezi", "müşteri edinimi", "dijital"), "Dijital bankacılık"),
        (("kredi", "finansman"), "Krediler ve finansman"),
        (("kart", "ödeme"), "Kartlar ve ödemeler"),
        (("personel", "çalışan"), "İstihdam"),
    )
    for terms, label in groups:
        if any(term in normalized for term in terms):
            return label
    return "Diğer bankacılık istatistikleri"


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()
