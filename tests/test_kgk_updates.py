from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.kgk_updates import KgkPayloadError, KgkUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "kgk_updates.html"


def load_fixture() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parses_official_kgk_list_shape() -> None:
    items = KgkUpdatesCollector.parse_html(
        load_fixture(),
        page_url="https://www.kgk.gov.tr/Assignments/2/0/Haberler-",
        feed_name="Standart ve Düzenleme Güncellemeleri",
    )

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-05T00:00:00+03:00"
    assert items[0].url.endswith("Duyuru%20-%2038.pdf")
    assert items[0].summary == "KGK · Standart ve Düzenleme Güncellemeleri"
    assert items[1].metadata["external_id"] == "5152"
    assert items[1].title.startswith("TFRS Uygulama Bildirimi")


def test_fetch_combines_feeds_and_deduplicates() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=load_fixture())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = KgkUpdatesCollector(
        client=client,
        feeds=(
            ("Duyurular", "https://www.kgk.gov.tr/duyurular"),
            ("Standartlar", "https://www.kgk.gov.tr/standartlar"),
        ),
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert len(items) == 2
    assert items[0].metadata["feed_name"] == "Standartlar"


def test_rejects_changed_page_shape() -> None:
    with pytest.raises(KgkPayloadError, match="kayıtları bulunamadı"):
        KgkUpdatesCollector.parse_html(
            "<html><body>bakım</body></html>",
            page_url="https://www.kgk.gov.tr/",
            feed_name="Duyurular",
        )
