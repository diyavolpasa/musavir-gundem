from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

RESMI_GAZETE_URL = "https://www.resmigazete.gov.tr/"
ISTANBUL = ZoneInfo("Europe/Istanbul")
TURKISH_MONTHS = {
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


class ResmiGazetePayloadError(ValueError):
    """Raised when the official gazette page no longer matches its expected shape."""


@dataclass(frozen=True, slots=True)
class ParsedIssue:
    issue_date: datetime
    issue_number: str
    edition: str
    items: tuple[RawItem, ...]
    last_mukerrer_url: str | None = None


class _GazetteIndexParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.issue_label = ""
        self.pdf_url: str | None = None
        self.last_mukerrer_url: str | None = None
        self.entries: list[tuple[str, str, str, str]] = []
        self._section = ""
        self._subsection = ""
        self._capture_kind: str | None = None
        self._capture_depth = 0
        self._parts: list[str] = []
        self._item_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if self._capture_kind is not None:
            if tag not in self._VOID_TAGS:
                self._capture_depth += 1
            if self._capture_kind == "item" and tag == "a" and attributes.get("href"):
                self._item_url = urljoin(self.page_url, attributes["href"] or "")
            if tag == "a":
                self._capture_pdf(attributes)
            return

        if tag == "a":
            href = attributes.get("href")
            title = _clean_text(attributes.get("title"))
            if href and "son mükerrer" in title.casefold():
                self.last_mukerrer_url = urljoin(self.page_url, href)
            self._capture_pdf(attributes)

        if tag == "span" and attributes.get("id") == "spanGazeteTarih":
            self._start_capture("issue")
        elif tag == "div" and "preview-title" in classes:
            self._start_capture("issue")
        elif tag == "div" and "html-title" in classes:
            self._start_capture("section")
        elif tag == "div" and "html-subtitle" in classes:
            self._start_capture("subsection")
        elif tag == "div" and "fihrist-item" in classes:
            self._start_capture("item")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, _tag: str) -> None:
        if self._capture_kind is None:
            return
        self._capture_depth -= 1
        if self._capture_depth > 0:
            return

        value = _clean_text(" ".join(self._parts))
        kind = self._capture_kind
        if kind == "issue":
            self.issue_label = value.removesuffix("PDF Görüntüle").strip()
        elif kind == "section":
            self._section = value
            self._subsection = ""
        elif kind == "subsection":
            self._subsection = value
        elif kind == "item" and self._item_url:
            self.entries.append((self._section, self._subsection, self._item_url, value))

        self._capture_kind = None
        self._capture_depth = 0
        self._parts = []
        self._item_url = None

    def handle_data(self, data: str) -> None:
        if self._capture_kind is not None:
            self._parts.append(data)

    def _start_capture(self, kind: str) -> None:
        self._capture_kind = kind
        self._capture_depth = 1
        self._parts = []
        self._item_url = None

    def _capture_pdf(self, attributes: dict[str, str | None]) -> None:
        href = attributes.get("href")
        title = _clean_text(attributes.get("title"))
        if href and (
            attributes.get("id") == "btnPdfGoruntule" or title.casefold() == "pdf görüntüle"
        ):
            self.pdf_url = urljoin(self.page_url, href)


class ResmiGazeteCollector(BaseCollector):
    code = "resmi_gazete"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        root_url: str = RESMI_GAZETE_URL,
        max_mukerrer: int = 10,
    ) -> None:
        self._client = client
        self._root_url = root_url
        self._max_mukerrer = max(0, min(max_mukerrer, 10))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            response = client.get(self._root_url)
            response.raise_for_status()
            issue = self.parse_page(
                self._decode_response(response),
                page_url=str(response.url),
            )
            items = list(issue.items)

            latest_mukerrer = self._latest_same_day_mukerrer(issue)
            if latest_mukerrer:
                for number in range(1, latest_mukerrer + 1):
                    url = self._mukerrer_url(issue, number)
                    mukerrer_response = client.get(url)
                    mukerrer_response.raise_for_status()
                    mukerrer_issue = self.parse_page(
                        self._decode_response(mukerrer_response),
                        page_url=str(mukerrer_response.url),
                        edition_hint=f"{number}. Mükerrer",
                    )
                    if mukerrer_issue.issue_date.date() != issue.issue_date.date():
                        raise ResmiGazetePayloadError(
                            "Mükerrer fihristi beklenen tarihten farklı bir sayı döndürdü"
                        )
                    items.extend(mukerrer_issue.items)

            return list({item.url: item for item in items}.values())
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_page(
        cls,
        html: str,
        *,
        page_url: str,
        edition_hint: str | None = None,
    ) -> ParsedIssue:
        parser = _GazetteIndexParser(page_url)
        parser.feed(html)
        issue_date, issue_number, edition = cls._parse_issue_label(
            parser.issue_label,
            edition_hint=edition_hint,
        )

        page_host = (urlparse(page_url).hostname or "").casefold()
        items: list[RawItem] = []
        for section, subsection, url, raw_title in parser.entries:
            if cls._is_ilan_section(section):
                continue
            if (urlparse(url).hostname or "").casefold() != page_host:
                continue
            title = re.sub(r"^[\s\-–—]+", "", _clean_text(raw_title))
            if not title:
                continue
            external_id = PurePosixPath(urlparse(url).path).stem
            context = " · ".join(part for part in (section, subsection) if part)
            summary_parts = [context] if context else []
            summary_parts.append(f"{issue_number} sayılı Resmî Gazete")
            if edition != "Normal":
                summary_parts.append(edition)
            metadata = {
                "external_id": external_id,
                "issue_number": issue_number,
                "edition": edition,
                "section": section,
                "subsection": subsection,
                "source_endpoint": page_url,
            }
            if parser.pdf_url:
                metadata["issue_pdf_url"] = parser.pdf_url
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    published_at=issue_date,
                    summary=" · ".join(summary_parts),
                    metadata=metadata,
                )
            )

        return ParsedIssue(
            issue_date=issue_date,
            issue_number=issue_number,
            edition=edition,
            items=tuple(items),
            last_mukerrer_url=parser.last_mukerrer_url,
        )

    @staticmethod
    def _decode_response(response: httpx.Response) -> str:
        for encoding in ("utf-8", "cp1254"):
            try:
                return response.content.decode(encoding)
            except UnicodeDecodeError:
                continue
        return response.content.decode("utf-8", errors="replace")

    @staticmethod
    def _parse_issue_label(
        label: str,
        *,
        edition_hint: str | None,
    ) -> tuple[datetime, str, str]:
        date_match = re.search(
            r"(\d{1,2})\s+(Ocak|Şubat|Mart|Nisan|Mayıs|Haziran|Temmuz|Ağustos|"
            r"Eylül|Ekim|Kasım|Aralık)\s+(\d{4})",
            label,
            flags=re.IGNORECASE,
        )
        number_match = re.search(r"(\d+)\s+Sayılı", label, flags=re.IGNORECASE)
        if date_match is None or number_match is None:
            raise ResmiGazetePayloadError("Resmî Gazete tarih veya sayı bilgisi bulunamadı")
        month = TURKISH_MONTHS[date_match.group(2).casefold()]
        issue_date = datetime(
            int(date_match.group(3)),
            month,
            int(date_match.group(1)),
            tzinfo=ISTANBUL,
        )
        edition_match = re.search(r"(\d+)\.\s*Mükerrer", label, flags=re.IGNORECASE)
        edition = (
            f"{edition_match.group(1)}. Mükerrer"
            if edition_match
            else edition_hint or "Normal"
        )
        return issue_date, number_match.group(1), edition

    @staticmethod
    def _is_ilan_section(section: str) -> bool:
        folded = unicodedata.normalize("NFKD", section.casefold())
        folded = "".join(char for char in folded if not unicodedata.combining(char))
        return "ilan bolumu" in folded.replace("ı", "i")

    def _latest_same_day_mukerrer(self, issue: ParsedIssue) -> int:
        if not issue.last_mukerrer_url or self._max_mukerrer == 0:
            return 0
        query = parse_qs(urlparse(issue.last_mukerrer_url).query)
        try:
            date_value = datetime.strptime(query["tarih"][0], "%Y-%m-%d").date()
            number = int(query["mukerrer"][0])
        except (KeyError, IndexError, TypeError, ValueError):
            return 0
        if date_value != issue.issue_date.date():
            return 0
        return min(max(number, 0), self._max_mukerrer)

    def _mukerrer_url(self, issue: ParsedIssue, number: int) -> str:
        parsed = urlparse(self._root_url)
        query = urlencode({"tarih": issue.issue_date.date().isoformat(), "mukerrer": number})
        return urlunparse((parsed.scheme, parsed.netloc, "/fihrist", "", query, ""))


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
