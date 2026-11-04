from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.sanayi_incentives import (
    SanayiIncentivesCollector,
    SanayiPayloadError,
)

FIXTURES = Path(__file__).parent / "fixtures"
INCLUDED_TERMS = (
    "yatırım teşvik",
    "devlet yardımları",
    "ar-ge",
    "vergi",
    "istisna",
    "kredi",
)
EXCLUDED_TERMS = ("personel alımı", "tanıtım toplantısı")


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_parses_narrow_tax_and_incentive_announcements() -> None:
    tuys_items = SanayiIncentivesCollector.parse_payload(
        _fixture("sanayi_tuys.json"),
        unit_code="tuys",
        unit_id="14a09761d390",
        unit_name="Teşvik Uygulama ve Yabancı Sermaye",
        included_terms=INCLUDED_TERMS,
        excluded_title_terms=EXCLUDED_TERMS,
    )
    atgm_items = SanayiIncentivesCollector.parse_payload(
        _fixture("sanayi_atgm.json"),
        unit_code="atgm",
        unit_id="c65cca912af6",
        unit_name="Ar-Ge Teşvikleri",
        included_terms=INCLUDED_TERMS,
        excluded_title_terms=EXCLUDED_TERMS,
    )

    assert len(tuys_items) == 2
    assert tuys_items[0].url == "https://www.sanayi.gov.tr/files/docs/announcement/yatirim-tesvik.pdf"
    assert tuys_items[0].published_at is not None
    assert tuys_items[0].published_at.isoformat() == "2026-01-02T00:00:00+03:00"
    assert tuys_items[1].metadata["document_type"] == "finansman_destegi"
    assert len(atgm_items) == 1
    assert atgm_items[0].metadata["document_type"] == "vergi_tesviki"
    assert atgm_items[0].url.endswith(
        "/merkez-birimi/c65cca912af6/duyurular/arge-vergi-istisnasi"
    )


def test_fetch_calls_only_configured_units_and_sorts_results() -> None:
    payloads = {
        "tuys": _fixture("sanayi_tuys.json"),
        "atgm": _fixture("sanayi_atgm.json"),
    }
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payloads[request.url.params["birimKodu"]])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SanayiIncentivesCollector(
        client=client,
        included_terms=INCLUDED_TERMS,
        excluded_title_terms=EXCLUDED_TERMS,
    )
    items = collector.fetch()
    client.close()

    assert [request.url.params["birimKodu"] for request in requests] == ["tuys", "atgm"]
    assert len(items) == 3
    assert items[0].title == "Ar-Ge Merkezi Vergi İstisnası Güncellendi"


def test_rejects_changed_shape_invalid_date_and_external_file() -> None:
    with pytest.raises(SanayiPayloadError, match="liste değil"):
        SanayiIncentivesCollector.parse_payload(
            {"items": []}, unit_code="tuys", unit_id="unit", unit_name="Birim"
        )

    invalid_date = _fixture("sanayi_tuys.json")
    assert isinstance(invalid_date, list)
    invalid_date[0]["date"] = "2 Ocak 2026"
    with pytest.raises(SanayiPayloadError, match="ayrıştırılamadı"):
        SanayiIncentivesCollector.parse_payload(
            invalid_date, unit_code="tuys", unit_id="unit", unit_name="Birim"
        )

    unsafe = _fixture("sanayi_tuys.json")
    assert isinstance(unsafe, list)
    unsafe[0]["fileName"] = "https://example.com/file.pdf"
    with pytest.raises(SanayiPayloadError, match="güvenli olmayan"):
        SanayiIncentivesCollector.parse_payload(
            unsafe, unit_code="tuys", unit_id="unit", unit_name="Birim"
        )
