from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.collectors.tbmm_proposals import TbmmPayloadError, TbmmProposalsCollector

FIXTURE = Path(__file__).parent / "fixtures" / "tbmm_proposals.json"


def _payload() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_parses_and_filters_relevant_proposals() -> None:
    items = TbmmProposalsCollector.parse_payload(_payload())

    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-10-02T00:00:00+03:00"
    assert items[0].metadata["proposal_no"] == "2/3907"
    assert items[0].metadata["status"] == "KOMİSYONDA"
    assert items[0].metadata["sponsor"] == "İzmir Milletvekili Murat BAKAN"
    assert items[0].metadata["pdf_url"] == "https://cdn.tbmm.gov.tr/metin/3907.pdf"
    assert items[1].title.startswith("5510 Sayılı")


def test_fetch_uses_one_request_and_sets_scan_limit() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = TbmmProposalsCollector(client=client, scan_limit=80).fetch()
    client.close()

    assert len(requests) == 1
    assert requests[0].url.params["length"] == "80"
    assert len(items) == 2


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(TbmmPayloadError, match="teklif listesi yok"):
        TbmmProposalsCollector.parse_payload({"recordsTotal": 1})

    invalid_date = _payload()
    invalid_date["data"][0]["baskanligaGelisTarihi"] = "2 Ekim 2026"  # type: ignore[index]
    with pytest.raises(TbmmPayloadError, match="tarihi ayrıştırılamadı"):
        TbmmProposalsCollector.parse_payload(invalid_date)

    unsafe = _payload()
    unsafe["data"][0]["onergeninOzeti"] = unsafe["data"][0][  # type: ignore[index]
        "onergeninOzeti"
    ].replace(
        "/Yasama/KanunTeklifi/11111111-1111-1111-1111-111111111111",
        "https://example.com/Yasama/KanunTeklifi/unsafe",
    )
    with pytest.raises(TbmmPayloadError, match="güvenli olmayan teklif bağlantısı"):
        TbmmProposalsCollector.parse_payload(unsafe)
