from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import pytest

from app.collectors.vdk_digital_updates import (
    VdkDigitalPayloadError,
    VdkDigitalUpdatesCollector,
)

FIXTURE = Path(__file__).parent / "fixtures" / "vdk_digital_updates.html"


def test_parses_classifies_and_infers_year_rollover() -> None:
    items = VdkDigitalUpdatesCollector.parse_html(
        FIXTURE.read_text(encoding="utf-8"),
        reference_date=date(2026, 10, 15),
    )

    assert len(items) == 4
    assert items[0].published_at is not None
    assert items[0].published_at.isoformat() == "2026-07-28T00:00:00+03:00"
    assert items[0].metadata["document_type"] == "denetim_takip"
    assert items[0].summary == "VDK · Denetim Takip Sistemi"
    assert items[2].metadata["document_type"] == "kilavuz"
    assert items[3].published_at is not None
    assert items[3].published_at.isoformat() == "2025-10-24T00:00:00+03:00"


def test_fetch_uses_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[{"content": {"rendered": FIXTURE.read_text(encoding="utf-8")}}],
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = VdkDigitalUpdatesCollector(client=client).fetch()
    client.close()

    assert len(requests) == 1
    assert len(items) == 4


def test_rejects_changed_api_shape() -> None:
    with pytest.raises(VdkDigitalPayloadError, match="sayfa kaydı bulunamadı"):
        VdkDigitalUpdatesCollector.parse_payload([])

    with pytest.raises(VdkDigitalPayloadError, match="duyuru içeriği bulunamadı"):
        VdkDigitalUpdatesCollector.parse_payload([{"content": {}}])


def test_rejects_changed_shape_invalid_date_and_external_link() -> None:
    with pytest.raises(VdkDigitalPayloadError, match="bulunamadı"):
        VdkDigitalUpdatesCollector.parse_html("<html></html>")

    invalid_date = FIXTURE.read_text(encoding="utf-8").replace("Tem", "July", 1)
    with pytest.raises(VdkDigitalPayloadError, match="ay adı tanınmadı"):
        VdkDigitalUpdatesCollector.parse_html(invalid_date)

    unsafe = FIXTURE.read_text(encoding="utf-8").replace(
        "/duyuru/mukellef-portali-detas", "https://example.com/duyuru/detas", 1
    )
    with pytest.raises(VdkDigitalPayloadError, match="güvenli olmayan"):
        VdkDigitalUpdatesCollector.parse_html(unsafe)
