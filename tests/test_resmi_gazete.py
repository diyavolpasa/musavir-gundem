from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.collectors.resmi_gazete import ResmiGazeteCollector, ResmiGazetePayloadError

FIXTURES = Path(__file__).parent / "fixtures"
NORMAL_HTML = (FIXTURES / "resmi_gazete_normal.html").read_text(encoding="utf-8")
MUKERRER_HTML = (FIXTURES / "resmi_gazete_mukerrer.html").read_text(encoding="utf-8")


def test_parses_mevzuat_and_excludes_ilan_section() -> None:
    issue = ResmiGazeteCollector.parse_page(
        NORMAL_HTML,
        page_url="https://www.resmigazete.gov.tr/",
    )

    assert issue.issue_number == "33399"
    assert issue.issue_date.isoformat() == "2026-10-13T00:00:00+03:00"
    assert issue.edition == "Normal"
    assert len(issue.items) == 2
    assert issue.items[0].title.startswith("Elektrikli Skuter")
    assert issue.items[0].metadata["section"] == "YÜRÜTME VE İDARE BÖLÜMÜ"
    assert issue.items[0].metadata["subsection"] == "YÖNETMELİKLER"
    assert issue.items[0].metadata["external_id"] == "20261013-1"
    assert "İlânları" not in " ".join(item.title for item in issue.items)


def test_fetch_collects_same_day_mukerrer_only() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/fihrist":
            assert request.url.params["tarih"] == "2026-10-13"
            assert request.url.params["mukerrer"] == "1"
            return httpx.Response(200, text=MUKERRER_HTML)
        return httpx.Response(200, text=NORMAL_HTML)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = ResmiGazeteCollector(client=client, root_url="https://www.resmigazete.gov.tr/")
    items = collector.fetch()
    client.close()

    assert len(requests) == 2
    assert len(items) == 3
    assert items[-1].metadata["edition"] == "1. Mükerrer"
    assert items[-1].url.endswith("20261013M1-1.pdf")


def test_ignores_older_last_mukerrer_link() -> None:
    older_link_html = NORMAL_HTML.replace("2026-10-13&amp;mukerrer=1", "2026-09-06&amp;mukerrer=1")
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, text=older_link_html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = ResmiGazeteCollector(client=client, root_url="https://www.resmigazete.gov.tr/")
    assert len(collector.fetch()) == 2
    assert requests == 1
    client.close()


def test_rejects_changed_page_shape() -> None:
    with pytest.raises(ResmiGazetePayloadError, match="tarih veya sayı"):
        ResmiGazeteCollector.parse_page(
            "<html><body>bakım</body></html>",
            page_url="https://www.resmigazete.gov.tr/",
        )
