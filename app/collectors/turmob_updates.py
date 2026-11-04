from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.collectors.base import BaseCollector, RawItem

TURMOB_CIRCULARS_URL = "https://www.turmob.org.tr/Sirkuler"
TURMOB_ANNOUNCEMENTS_URL = "https://www.turmob.org.tr/Haberler"
ISTANBUL = ZoneInfo("Europe/Istanbul")
DATE_PATTERN = re.compile(r"\b(\d{2}\.\d{2}\.\d{4})\b")
UUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    flags=re.IGNORECASE,
)


class TurmobPayloadError(ValueError):
    """Raised when a TÜRMOB list page no longer matches its expected shape."""


class _BlueListParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.cards: list[dict[str, str]] = []
        self._list_depth = 0
        self._card: dict[str, str] | None = None
        self._card_depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if self._list_depth == 0:
            if tag == "ul" and "blue-list" in classes:
                self._list_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._list_depth += 1

        if self._card is None:
            if tag == "li":
                self._card = {}
                self._card_depth = 1
            return

        if tag not in self._VOID_TAGS:
            self._card_depth += 1
            if self._field is not None:
                self._field_depth += 1

        if self._field is not None:
            return
        if tag == "a" and attributes.get("href") and "url" not in self._card:
            self._card["url"] = urljoin(self.page_url, (attributes["href"] or "").strip())
        elif tag == "p" and "meta" not in self._card:
            self._start_field("meta")
        elif tag == "span" and "url" in self._card and "title" not in self._card:
            self._start_field("title")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, _tag: str) -> None:
        if self._list_depth == 0:
            return
        if self._card is not None:
            if self._field is not None:
                self._field_depth -= 1
                if self._field_depth == 0:
                    self._card[self._field] = _clean_text(" ".join(self._parts))
                    self._field = None
                    self._parts = []
            self._card_depth -= 1
            if self._card_depth == 0:
                self.cards.append(self._card)
                self._card = None
        self._list_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._field is not None:
            self._parts.append(data)

    def _start_field(self, field_name: str) -> None:
        self._field = field_name
        self._field_depth = 1
        self._parts = []


class TurmobUpdatesCollector(BaseCollector):
    code = "turmob"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        feeds: tuple[tuple[str, str, str], ...] = (
            ("sirkuler", "Mevzuat Sirkülerleri", TURMOB_CIRCULARS_URL),
            ("duyuru", "Haberler ve Duyurular", TURMOB_ANNOUNCEMENTS_URL),
        ),
        max_items_per_feed: int = 10,
    ) -> None:
        self._client = client
        self._feeds = feeds
        self._max_items_per_feed = max(1, min(max_items_per_feed, 50))

    def fetch(self) -> list[RawItem]:
        owns_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem/0.1 (+yerel-gundem-takip)"},
        )
        try:
            items: list[RawItem] = []
            for feed_kind, feed_name, url in self._feeds:
                response = client.get(url)
                response.raise_for_status()
                items.extend(
                    self.parse_html(
                        response.text,
                        page_url=str(response.url),
                        feed_kind=feed_kind,
                        feed_name=feed_name,
                        max_items=self._max_items_per_feed,
                    )
                )
            return list({item.url: item for item in items}.values())
        finally:
            if owns_client:
                client.close()

    @classmethod
    def parse_html(
        cls,
        html: str,
        *,
        page_url: str,
        feed_kind: str,
        feed_name: str,
        max_items: int = 10,
    ) -> list[RawItem]:
        parser = _BlueListParser(page_url)
        parser.feed(html)
        if not parser.cards:
            raise TurmobPayloadError("TÜRMOB liste kayıtları bulunamadı")

        items: list[RawItem] = []
        for card in parser.cards:
            if len(items) >= max_items:
                break
            if not card.get("url") or not card.get("title") or not card.get("meta"):
                raise TurmobPayloadError("TÜRMOB liste kaydında zorunlu alan eksik")
            date_match = DATE_PATTERN.search(card["meta"])
            if date_match is None:
                continue
            try:
                published_at = datetime.strptime(date_match.group(1), "%d.%m.%Y").replace(
                    tzinfo=ISTANBUL
                )
            except ValueError as exc:
                raise TurmobPayloadError(
                    f"TÜRMOB yayın tarihi ayrıştırılamadı: {date_match.group(1)}"
                ) from exc

            parsed_url = urlparse(card["url"])
            if parsed_url.scheme not in {"http", "https"}:
                continue
            topic, sequence = cls._circular_context(card["meta"], feed_kind)
            external_match = UUID_PATTERN.search(parsed_url.path)
            external_id = external_match.group(0) if external_match else parsed_url.path
            summary_parts = [f"TÜRMOB · {feed_name}"]
            if topic:
                summary_parts.append(topic)
            if sequence:
                summary_parts.append(f"No: {sequence}")
            items.append(
                RawItem(
                    url=card["url"],
                    title=card["title"],
                    published_at=published_at,
                    summary=" · ".join(summary_parts),
                    metadata={
                        "external_id": external_id,
                        "feed_kind": feed_kind,
                        "feed_name": feed_name,
                        "topic": topic,
                        "sequence": sequence,
                        "source_endpoint": page_url,
                    },
                )
            )
        return items

    @staticmethod
    def _circular_context(meta: str, feed_kind: str) -> tuple[str, str]:
        if feed_kind != "sirkuler":
            return "", ""
        match = re.match(r"^(.*?)\s*/\s*\d{2}\.\d{2}\.\d{4}\s*/\s*([^/]+)$", meta)
        if not match:
            return "", ""
        return _clean_text(match.group(1)), _clean_text(match.group(2))


def _clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()
