from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.aym_norm_decisions import (
    AymNormDecisionsCollector,
    AymPayloadError,
)

FIXTURES = Path(__file__).parent / "fixtures"
INCLUDED_TERMS = (
    "vergi usul",
    "mükellef",
    "mali müşavir",
    "serbest muhasebeci",
)


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_parses_only_relevant_norm_decisions() -> None:
    items = AymNormDecisionsCollector.parse_payload(
        _fixture("aym_vergi.json"),
        query="vergi",
        included_terms=INCLUDED_TERMS,
    )

    assert len(items) == 1
    assert items[0].title == "AYM E.2026/32, K.2026/129 Sayılı Karar"
    assert items[0].url.endswith("/ND/2026/129")
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-08-10T09:08:38+03:00"
    assert items[0].metadata["document_type"] == "vergi_usul_ceza"
    assert items[0].metadata["matched_query"] == "vergi"
    assert "<p>" not in items[0].metadata["source_description"]


def test_fetch_posts_each_query_deduplicates_and_sorts() -> None:
    payloads = {
        "vergi": _fixture("aym_vergi.json"),
        "muhasebe": _fixture("aym_muhasebe.json"),
    }
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json=payloads[body["query"]])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = AymNormDecisionsCollector(
        client=client,
        queries=("vergi", "muhasebe"),
        included_terms=INCLUDED_TERMS,
    )
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert all(request.method == "POST" for request in requests)
    assert len(items) == 2
    assert items[0].title == "AYM E.2026/74, K.2026/151 Sayılı Karar"


def test_rejects_changed_shape_invalid_date_number_and_root() -> None:
    with pytest.raises(AymPayloadError, match="karar listesi"):
        AymNormDecisionsCollector.parse_payload({}, query="vergi")

    invalid_date = _fixture("aym_vergi.json")
    assert isinstance(invalid_date, dict)
    invalid_date["data"][0]["yayinTarihi"] = "10 Ağustos 2026"
    with pytest.raises(AymPayloadError, match="ayrıştırılamadı"):
        AymNormDecisionsCollector.parse_payload(invalid_date, query="vergi")

    invalid_number = _fixture("aym_vergi.json")
    assert isinstance(invalid_number, dict)
    invalid_number["data"][0]["kararNo"] = "K.2026-129"
    with pytest.raises(AymPayloadError, match="numarası geçersiz"):
        AymNormDecisionsCollector.parse_payload(invalid_number, query="vergi")

    with pytest.raises(AymPayloadError, match="güvenli olmayan"):
        AymNormDecisionsCollector.parse_payload(
            _fixture("aym_vergi.json"),
            query="vergi",
            root_url="https://example.com/",
        )
