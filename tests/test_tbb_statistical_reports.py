from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.collectors.tbb_statistical_reports import (
    TbbPayloadError,
    TbbStatisticalReportsCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tbb_statistical_reports.html"
DETAIL_FIXTURE = Path(__file__).parent / "fixtures" / "tbb_report_detail.html"
ISTANBUL = ZoneInfo("Europe/Istanbul")


def test_parses_monthly_and_annual_reports_with_period_dates() -> None:
    items, has_next = TbbStatisticalReportsCollector.parse_page(
        FIXTURE.read_text(encoding="utf-8")
    )

    assert has_next is True
    assert len(items) == 2
    assert items[0].url.endswith("/2026-eylul-cagri-merkezi-istatistikleri")
    assert items[0].published_at == datetime(2026, 9, 30, 12, tzinfo=ISTANBUL)
    assert items[0].metadata["date_kind"] == "report_period"
    assert items[0].metadata["period_date"] == "2026-09-30"
    assert items[0].metadata["report_type"] == "Dijital bankacılık"
    assert items[1].published_at == datetime(2025, 12, 31, 12, tzinfo=ISTANBUL)
    assert items[1].summary == "TBB, Bankalarımız verisini 2025 Yıllık dönemi için yayımladı."


def test_rejects_page_without_recognized_official_reports() -> None:
    with pytest.raises(TbbPayloadError):
        TbbStatisticalReportsCollector.parse_page(
            '<a class="node-title" href="https://example.com/bad">2026 Eylül - Test</a>'
        )


def test_parses_only_official_tbb_report_attachments() -> None:
    attachments = TbbStatisticalReportsCollector.parse_detail(
        DETAIL_FIXTURE.read_text(encoding="utf-8"),
        source_url=(
            "https://www.tbb.org.tr/istatistiki-raporlar/"
            "2026-eylul-cagri-merkezi-istatistikleri"
        ),
    )

    assert [attachment["format"] for attachment in attachments] == ["PDF", "XLS"]
    assert all(
        attachment["url"].startswith("https://www.tbb.org.tr/download/")
        for attachment in attachments
    )


def test_initial_scan_backfills_one_year_and_stops_after_two_old_pages() -> None:
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "0"))
        requested_pages.append(page)
        periods = {
            0: ("2026 Eylül", "guncel"),
            1: ("2026 Ocak", "yil-ici"),
            2: ("2025 Ekim", "eski-1"),
            3: ("2025 Eylül", "eski-2"),
        }
        period, slug = periods[page]
        html = (
            f'<a class="node-title" href="/istatistiki-raporlar/{slug}">'
            f"{period} - Örnek Rapor</a>"
            f'<a href="/istatistiki-raporlar/search?page={page + 1}">Sonraki</a>'
        )
        return httpx.Response(200, text=html, request=request)

    collector = TbbStatisticalReportsCollector(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        initial_backfill=True,
        enrich_details=False,
        now=datetime(2026, 11, 3, 10, tzinfo=ISTANBUL),
    )
    items = collector.fetch()

    assert requested_pages == [0, 1, 2, 3]
    assert [item.metadata["period"] for item in items] == ["2026 Eylül", "2026 Ocak"]


def test_regular_scan_reads_only_configured_recent_pages() -> None:
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "0"))
        requested_pages.append(page)
        html = (
            f'<a class="node-title" href="/istatistiki-raporlar/rapor-{page}">'
            f"2026 Eylül - Rapor {page}</a>"
            f'<a href="/istatistiki-raporlar/search?page={page + 1}">Sonraki</a>'
        )
        return httpx.Response(200, text=html, request=request)

    collector = TbbStatisticalReportsCollector(
        client=httpx.Client(transport=httpx.MockTransport(handler)), regular_pages=2
        , enrich_details=False
    )

    assert len(collector.fetch()) == 2
    assert requested_pages == [0, 1]


def test_fetch_enriches_report_with_downloadable_files() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search"):
            html = (
                '<a class="node-title" href="/istatistiki-raporlar/test-raporu">'
                "2026 Eylül - Çağrı Merkezi İstatistikleri</a>"
            )
        else:
            html = DETAIL_FIXTURE.read_text(encoding="utf-8")
        return httpx.Response(200, text=html, request=request)

    collector = TbbStatisticalReportsCollector(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    items = collector.fetch()

    assert items[0].metadata["attachment_count"] == 2
    assert items[0].metadata["attachments"][0]["format"] == "PDF"
    assert items[0].metadata["data_links"][0]["report_id"] == "11243"
