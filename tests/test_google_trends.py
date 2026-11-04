from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import TrendObservation, TrendRun
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.google_trends import (
    GoogleTrendsCollector,
    GoogleTrendsParseError,
    TrendItem,
    run_google_trends,
)
from app.web.app import create_app


def _page(rows: list[list[object]]) -> bytes:
    payload = json.dumps([None, rows], ensure_ascii=False, separators=(",", ":"))
    return (
        "<html><script>AF_initDataCallback({key: 'ds:0', hash: '2', data:"
        f"{payload}, sideChannel: {{}}}});</script></html>"
    ).encode()


def _row(
    query: str,
    *,
    categories: list[int],
    ended: bool = False,
) -> list[object]:
    return [
        query,
        None,
        "TR",
        [1_760_850_000],
        [1_760_853_600] if ended else None,
        None,
        50_000,
        None,
        1_000,
        ["türk lirası", "mevduat faizi"],
        categories,
    ]


def test_parser_selects_business_finance_and_maps_fields() -> None:
    items = GoogleTrendsCollector.parse_page(
        _page([_row("banka", categories=[3]), _row("futbol", categories=[17])])
    )

    assert len(items) == 1
    assert items[0].query == "banka"
    assert items[0].search_volume == 50_000
    assert items[0].growth_percent == 1_000
    assert items[0].status == "active"
    assert items[0].related_queries == ("türk lirası", "mevduat faizi")


def test_parser_rejects_missing_structured_data() -> None:
    try:
        GoogleTrendsCollector.parse_page(b"<html></html>")
    except GoogleTrendsParseError as exc:
        assert "veri bölümü" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Parse error expected")


class _Collector:
    def __init__(self, query: str) -> None:
        self.query = query

    def fetch(self) -> list[TrendItem]:
        return [
            TrendItem(
                query=self.query,
                search_volume=20_000,
                growth_percent=500,
                started_at=datetime(2026, 10, 19, 8, tzinfo=UTC).replace(tzinfo=None),
                ended_at=None,
                related_queries=("banka kredisi",),
            )
        ]


def test_runs_keep_independent_history_and_web_searches_it(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "trends.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)

    first = run_google_trends(factory, _Collector("banka"))  # type: ignore[arg-type]
    second = run_google_trends(factory, _Collector("merkez bankası"))  # type: ignore[arg-type]

    assert first.status == second.status == "success"
    with factory() as session:
        assert session.scalar(select(func.count(TrendRun.id))) == 2
        assert session.scalar(select(func.count(TrendObservation.id))) == 2

    with TestClient(create_app(factory, auth_enabled=False)) as client:
        latest = client.get("/trends")
        history = client.get("/trends", params={"q": "banka"})

    assert latest.status_code == 200
    assert "merkez bankası" in latest.text
    assert ">banka<" not in latest.text
    assert history.status_code == 200
    assert ">banka<" in history.text
    assert "Google Trends" in history.text
