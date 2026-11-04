from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TCMB_PRESS_ARCHIVE_URL = (
    "https://www.tcmb.gov.tr/wps/wcm/connect/TR/TCMB%2BTR/"
    "Main%2BMenu/Duyurular/Basin"
)
TCMB_REDISCOUNT_URL = (
    "https://www.tcmb.gov.tr/wps/wcm/connect/TR/TCMB%20TR/Main%20Menu/"
    "Temel%20Faaliyetler/Para%20Politikasi/Reeskont%20ve%20Avans%20Faiz%20Oranlari"
)
ISTANBUL = ZoneInfo("Europe/Istanbul")

TURKISH_MONTHS = {
    "ocak": 1,
    "subat": 2,
    "mart": 3,
    "nisan": 4,
    "mayis": 5,
    "haziran": 6,
    "temmuz": 7,
    "agustos": 8,
    "eylul": 9,
    "ekim": 10,
    "kasim": 11,
    "aralik": 12,
}


class TcmbInterestRatePayloadError(ValueError):
    """Raised when a TCMB interest-rate page no longer has the expected shape."""


class _TcmbHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.rows: list[list[str]] = []
        self._href: str | None = None
        self._link_parts: list[str] = []
        self._row: list[str] | None = None
        self._cell_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._link_parts = []
        elif tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell_parts = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        if self._href is not None:
            self._link_parts.append(data)
        if self._cell_parts is not None:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((self._clean(self._link_parts), self._href))
            self._href = None
            self._link_parts = []
        elif tag in {"td", "th"} and self._cell_parts is not None:
            assert self._row is not None
            self._row.append(self._clean(self._cell_parts))
            self._cell_parts = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
            self._cell_parts = None

    def text(self) -> str:
        return self._clean(self.text_parts)

    @staticmethod
    def _clean(parts: list[str]) -> str:
        return re.sub(r"\s+", " ", unescape(" ".join(parts))).strip()


class TcmbInterestRateCollector(BaseCollector):
    code = "tcmb_faiz"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        policy_archive_url: str = TCMB_PRESS_ARCHIVE_URL,
        rediscount_url: str = TCMB_REDISCOUNT_URL,
        current_year: int | None = None,
    ) -> None:
        self._client = client
        self._policy_archive_url = policy_archive_url.rstrip("/")
        self._rediscount_url = rediscount_url
        self._current_year = current_year or datetime.now(ISTANBUL).year

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            policy_url = self._latest_policy_url(client)
            policy_response = client.get(policy_url)
            policy_response.raise_for_status()
            policy_item = self.parse_policy_detail(
                policy_response.text,
                page_url=str(policy_response.url),
            )

            rediscount_response = client.get(self._rediscount_url)
            rediscount_response.raise_for_status()
            rediscount_item = self.parse_rediscount_table(
                rediscount_response.text,
                page_url=str(rediscount_response.url),
            )
            return [policy_item, rediscount_item]
        finally:
            if owns_client:
                client.close()

    def _latest_policy_url(self, client: httpx.Client) -> str:
        for year in (self._current_year, self._current_year - 1):
            archive_url = f"{self._policy_archive_url}/{year}"
            response = client.get(archive_url)
            response.raise_for_status()
            links = self.parse_policy_archive(response.text, base_url=str(response.url))
            if links:
                return links[0]
        raise TcmbInterestRatePayloadError("TCMB arşivinde faiz kararı bulunamadı")

    @classmethod
    def parse_policy_archive(cls, html: str, *, base_url: str) -> list[str]:
        parser = _TcmbHtmlParser()
        parser.feed(html)
        decisions: list[tuple[int, int, str]] = []
        for text, href in parser.links:
            normalized = cls._normalize(text)
            if "faiz oranlarina iliskin basin duyurusu" not in normalized:
                continue
            match = re.search(r"\((\d{4})-(\d+)\)", text)
            if not match:
                continue
            url = urljoin(base_url, href)
            if cls._is_safe_tcmb_url(url):
                decisions.append((int(match.group(1)), int(match.group(2)), url))
        decisions.sort(reverse=True)
        return [url for _, _, url in decisions]

    @classmethod
    def parse_policy_detail(cls, html: str, *, page_url: str) -> RawItem:
        parser = _TcmbHtmlParser()
        parser.feed(html)
        text = parser.text()
        normalized = cls._normalize(text)

        release_match = re.search(r"sayi:\s*(\d{4}-\d+)", normalized)
        date_match = re.search(
            r"\b(\d{1,2})\s+"
            r"(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)"
            r"\s+(\d{4})\b",
            normalized,
        )
        policy_match = re.search(
            r"politika faizi olan bir hafta vadeli repo ihale faiz oraninin yuzde\s+"
            r"(\d+(?:[,.]\d+)?)",
            normalized,
        )
        lending_match = re.search(
            r"gecelik vadede borc verme faiz oranini yuzde\s+(\d+(?:[,.]\d+)?)",
            normalized,
        )
        borrowing_match = re.search(
            r"gecelik vadede borclanma faiz oranini(?: ise)? yuzde\s+"
            r"(\d+(?:[,.]\d+)?)",
            normalized,
        )
        if not all(
            (release_match, date_match, policy_match, lending_match, borrowing_match)
        ):
            raise TcmbInterestRatePayloadError("TCMB politika faizi duyurusu ayrıştırılamadı")
        if not cls._is_safe_tcmb_url(page_url):
            raise TcmbInterestRatePayloadError("TCMB politika faizi bağlantısı güvenli değil")

        decision_date = date(
            int(date_match.group(3)),
            TURKISH_MONTHS[date_match.group(2)],
            int(date_match.group(1)),
        )
        policy_rate = policy_match.group(1).replace(".", ",")
        lending_rate = lending_match.group(1).replace(".", ",")
        borrowing_rate = borrowing_match.group(1).replace(".", ",")
        release_no = release_match.group(1)
        return RawItem(
            url=page_url,
            title=f"TCMB Politika Faizi Kararı — {decision_date:%d.%m.%Y}",
            published_at=datetime.combine(decision_date, time(14), tzinfo=ISTANBUL),
            summary=(
                f"Politika faizi %{policy_rate}; gecelik borç verme %{lending_rate}; "
                f"gecelik borçlanma %{borrowing_rate}."
            ),
            metadata={
                "external_id": release_no,
                "decision_date": decision_date.isoformat(),
                "policy_rate": policy_rate,
                "overnight_lending_rate": lending_rate,
                "overnight_borrowing_rate": borrowing_rate,
                "source_endpoint": page_url,
            },
        )

    @classmethod
    def parse_rediscount_table(cls, html: str, *, page_url: str) -> RawItem:
        parser = _TcmbHtmlParser()
        parser.feed(html)
        rate_rows: list[tuple[date, str, str]] = []
        for row in parser.rows:
            if len(row) < 3:
                continue
            try:
                effective_date = datetime.strptime(row[0], "%d.%m.%Y").date()
            except ValueError:
                continue
            rediscount_rate = cls._rate_value(row[1])
            advance_rate = cls._rate_value(row[2])
            if rediscount_rate and advance_rate:
                rate_rows.append((effective_date, rediscount_rate, advance_rate))
        if not rate_rows:
            raise TcmbInterestRatePayloadError("TCMB reeskont ve avans tablosu ayrıştırılamadı")
        if not cls._is_safe_tcmb_url(page_url):
            raise TcmbInterestRatePayloadError("TCMB reeskont bağlantısı güvenli değil")

        effective_date, rediscount_rate, advance_rate = max(rate_rows)
        item_url = f"{page_url.split('#', 1)[0]}#{effective_date.isoformat()}"
        return RawItem(
            url=item_url,
            title=f"TCMB Reeskont ve Avans Faizleri — {effective_date:%d.%m.%Y}",
            published_at=datetime.combine(effective_date, time(0), tzinfo=ISTANBUL),
            summary=(
                f"Reeskont işlemlerinde iskonto oranı %{rediscount_rate}; "
                f"avans işlemlerinde faiz oranı %{advance_rate}."
            ),
            metadata={
                "external_id": f"reeskont-{effective_date.isoformat()}",
                "effective_date": effective_date.isoformat(),
                "rediscount_rate": rediscount_rate,
                "advance_rate": advance_rate,
                "source_endpoint": page_url,
            },
        )

    @staticmethod
    def _rate_value(value: str) -> str | None:
        match = re.search(r"\d+(?:[,.]\d+)?", value)
        return match.group(0).replace(".", ",") if match else None

    @staticmethod
    def _is_safe_tcmb_url(value: str) -> bool:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            hostname == "tcmb.gov.tr" or hostname.endswith(".tcmb.gov.tr")
        )

    @staticmethod
    def _normalize(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", value.casefold().replace("ı", "i"))
        return "".join(char for char in decomposed if not unicodedata.combining(char))
