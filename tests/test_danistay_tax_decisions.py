from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.danistay_tax_decisions import (
    DanistayPayloadError,
    DanistayTaxDecisionsCollector,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _payload() -> object:
    return json.loads((FIXTURES / "danistay_vergi.json").read_text(encoding="utf-8"))


def test_parses_tax_decisions_and_builds_official_links() -> None:
    items = DanistayTaxDecisionsCollector.parse_payload(
        _payload(), query_terms=("vergi usul kanunu", "katma değer vergisi")
    )

    assert len(items) == 2
    assert items[0].title == (
        "Danıştay Vergi Dava Daireleri Kurulu E.2025/412, K.2026/87"
    )
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-03-12T00:00:00+03:00"
    assert items[0].url.startswith("https://karararama.danistay.gov.tr/getDokuman?")
    assert items[0].metadata["matched_terms"] == ["vergi usul kanunu"]


def test_fetch_uses_official_search_session() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, text="<html>Karar Arama</html>")
        if request.url.path == "/arama":
            return httpx.Response(200, text='<table id="detayAramaSonuclar"></table>')
        return httpx.Response(200, json=_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = DanistayTaxDecisionsCollector(
        client=client,
        queries=("vergi usul kanunu",),
    )
    items = collector.fetch()
    client.close()

    assert len(items) == 2
    assert [request.url.path for request in requests] == ["/", "/arama", "/aramalist"]
    body = json.loads(requests[-1].content.decode("utf-8"))
    assert body["data"]["orKelimeler"] == ['"vergi usul kanunu"']
    assert body["data"]["pageNumber"] == 1


def test_rejects_service_errors_changed_shape_and_unsafe_url() -> None:
    with pytest.raises(DanistayPayloadError, match="servisi hata döndürdü"):
        DanistayTaxDecisionsCollector.parse_payload(
            {"data": None, "metadata": {"FMTY": "ERROR", "FMTE": "Hata oluştu"}}
        )
    with pytest.raises(DanistayPayloadError, match="karar listesi"):
        DanistayTaxDecisionsCollector.parse_payload({"data": {}, "metadata": {}})
    with pytest.raises(DanistayPayloadError, match="güvenli olmayan"):
        DanistayTaxDecisionsCollector.parse_payload(
            _payload(), root_url="https://example.com/"
        )
