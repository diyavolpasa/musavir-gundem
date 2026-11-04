from datetime import datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.collectors.base import RawItem
from app.db.models import Document, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.economic_indicators import EconomicIndicatorSnapshot, _load_snapshot
from app.web import app as web_app

ISTANBUL = ZoneInfo("Europe/Istanbul")


def test_indicator_snapshot_combines_live_sources_and_tolerates_partial_failure() -> None:
    now = datetime(2026, 11, 2, 10, 30, tzinfo=ISTANBUL)
    exchange_item = RawItem(
        url="https://www.tcmb.gov.tr/kurlar/202611/02112026.xml",
        title="Kurlar",
        metadata={
            "bulletin_date": "2026-11-02",
            "rates": {
                "USD": {
                    "name": "ABD DOLARI",
                    "unit": 1,
                    "forex_buying": "40.1000",
                    "forex_selling": "40.2000",
                }
            },
        },
    )
    policy_item = RawItem(
        url="https://www.tcmb.gov.tr/policy",
        title="Faiz",
        metadata={
            "decision_date": "2026-10-22",
            "policy_rate": "35",
            "overnight_lending_rate": "38",
            "overnight_borrowing_rate": "33,5",
        },
    )

    def failing_inflation() -> list[RawItem]:
        raise RuntimeError("servis geçici olarak kapalı")

    snapshot = _load_snapshot(
        now=now,
        exchange_loader=lambda: [exchange_item],
        interest_loader=lambda: [policy_item],
        inflation_loader=failing_inflation,
    )

    assert snapshot.exchange_date == "2026-11-02"
    assert snapshot.exchange_rates[0]["code"] == "USD"
    assert snapshot.policy is not None
    assert snapshot.policy["rate"] == "35"
    assert snapshot.inflation is None
    assert snapshot.errors == (
        "TÜİK enflasyon bülteni alınamadı: servis geçici olarak kapalı",
    )


def test_indicators_page_is_independent_from_document_archive(
    tmp_path: Path, monkeypatch: object
) -> None:
    engine = create_sqlite_engine(tmp_path / "indicators.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory.begin() as session:
        source = Source(
            code="tbb_istatistik",
            name="TBB Bankacılık İstatistikleri",
            source_type="tbb_statistical_reports_html",
            category="istatistik",
            enabled=True,
        )
        session.add(source)
        session.flush()
        url = "https://www.tbb.org.tr/istatistiki-raporlar/2026-eylul-krediler"
        session.add(
            Document(
                source_id=source.id,
                url=url,
                url_hash=sha256(url.encode()).hexdigest(),
                title="2026 Eylül - Tüketici Kredileri",
                summary_one_line="TBB kredi verileri.",
                published_at=datetime(2026, 9, 30, 12),
                fetched_at=datetime(2026, 11, 2, 10, 30),
                item_metadata={
                    "period": "2026 Eylül",
                    "report_type": "Krediler ve finansman",
                    "attachments": [
                        {"url": "https://www.tbb.org.tr/download/node/1/field_x/2", "format": "XLS"}
                    ],
                },
            )
        )
    snapshot = EconomicIndicatorSnapshot(
        fetched_at=datetime(2026, 11, 2, 10, 30, tzinfo=ISTANBUL),
        exchange_date="2026-11-02",
        exchange_rates=(
            {
                "code": "USD",
                "name": "ABD DOLARI",
                "unit": 1,
                "buying": "40.1000",
                "selling": "40.2000",
                "url": "https://www.tcmb.gov.tr/kurlar/today.xml",
            },
        ),
        policy=None,
        rediscount=None,
        inflation=None,
        errors=(),
    )
    monkeypatch.setattr(web_app, "get_economic_indicators", lambda **_kwargs: snapshot)  # type: ignore[attr-defined]

    with TestClient(
        web_app.create_app(factory, auth_enabled=False)
    ) as client:
        response = client.get("/indicators")
        filtered = client.get(
            "/indicators",
            params={"q": "tüketici", "report_type": "Krediler ve finansman"},
        )
        today = client.get("/")
        archive = client.get("/items")

    assert response.status_code == 200
    assert "Destekleyici Veriler" in response.text
    assert "40.1000" in response.text
    assert "2026 Eylül - Tüketici Kredileri" in response.text
    assert "XLS indir" in response.text
    assert filtered.status_code == 200
    assert "2026 Eylül - Tüketici Kredileri" in filtered.text
    assert "2026 Eylül - Tüketici Kredileri" not in today.text
    assert "2026 Eylül - Tüketici Kredileri" not in archive.text
