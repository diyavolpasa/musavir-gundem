from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.asmmmo_updates import AsmmmoPayloadError, AsmmmoUpdatesCollector

FIXTURE = Path(__file__).parent / "fixtures" / "asmmmo_updates.html"


def test_parses_official_legislation_cards() -> None:
    items = AsmmmoUpdatesCollector.parse_html(FIXTURE.read_text(encoding="utf-8"))

    assert len(items) == 2
    assert items[0].title == "Vergi Usul Kanunu Genel Tebliği (Sıra No: 596)"
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-11T00:00:00+03:00"
    assert items[0].metadata["external_id"] == (
        "vergi-usul-kanunu-genel-tebligi-sira-no-596"
    )
    assert items[0].summary == "Ankara SMMMO · Mevzuat Duyuruları"


def test_fetch_uses_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = AsmmmoUpdatesCollector(client=client).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 2


def test_rejects_changed_shape_and_external_link() -> None:
    with pytest.raises(AsmmmoPayloadError, match="bulunamadı"):
        AsmmmoUpdatesCollector.parse_html("<html></html>")

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/haberler/mevzuat-duyurulari/vergi-usul-kanunu-genel-tebligi-sira-no-596",
        "https://example.com/untrusted",
        1,
    )
    with pytest.raises(AsmmmoPayloadError, match="güvenli olmayan"):
        AsmmmoUpdatesCollector.parse_html(unsafe)
