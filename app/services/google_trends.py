from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import TrendObservation, TrendRun
from app.services.event_processing import refresh_trend_scores

logger = logging.getLogger(__name__)

TRENDS_URL = "https://trends.google.com/trending"
BUSINESS_FINANCE_CATEGORY = 3
_DATA_PATTERN = re.compile(
    rb"AF_initDataCallback\(\{key: .ds:0., hash: .2., data:(.*?), sideChannel: \{\}\}\);",
    re.DOTALL,
)
_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})


class GoogleTrendsParseError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class TrendItem:
    query: str
    search_volume: int
    growth_percent: int
    started_at: datetime
    ended_at: datetime | None
    related_queries: tuple[str, ...]

    @property
    def status(self) -> str:
        return "active" if self.ended_at is None else "ended"


@dataclass(frozen=True, slots=True)
class TrendRunOutcome:
    run_id: str
    status: str
    items_found: int
    error_kind: str | None = None
    error_message: str | None = None


def normalize_trend_query(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).translate(_TR_LOWER).lower()
    return " ".join(normalized.split())


class GoogleTrendsCollector:
    """Fetch the server-rendered Trending Now snapshot for Türkiye."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client

    def fetch(self) -> list[TrendItem]:
        client = self._client or httpx.Client(
            timeout=30,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
                )
            },
        )
        should_close = self._client is None
        try:
            response = client.get(
                TRENDS_URL,
                params={"geo": "TR", "hl": "tr", "category": "3", "hours": "24"},
            )
            response.raise_for_status()
            return self.parse_page(response.content)
        finally:
            if should_close:
                client.close()

    @staticmethod
    def parse_page(content: bytes) -> list[TrendItem]:
        match = _DATA_PATTERN.search(content)
        if match is None:
            raise GoogleTrendsParseError("Google Trends veri bölümü bulunamadı")
        try:
            payload = json.loads(match.group(1).decode("utf-8"))
            rows = payload[1]
        except (UnicodeDecodeError, json.JSONDecodeError, IndexError, TypeError) as exc:
            raise GoogleTrendsParseError("Google Trends veri yapısı çözümlenemedi") from exc
        if not isinstance(rows, list):
            raise GoogleTrendsParseError("Google Trends kayıt listesi bulunamadı")

        items: list[TrendItem] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, list) or len(row) < 11:
                continue
            categories = row[10]
            if not isinstance(categories, list) or BUSINESS_FINANCE_CATEGORY not in categories:
                continue
            try:
                query = str(row[0]).strip()
                started_at = _timestamp_from_cell(row[3], "başlangıç")
                ended_at = (
                    _timestamp_from_cell(row[4], "bitiş") if row[4] is not None else None
                )
                volume = int(row[6] or 0)
                growth = int(row[8] or 0)
            except (TypeError, ValueError, IndexError) as exc:
                raise GoogleTrendsParseError(
                    "Google Trends kaydında beklenmeyen alan yapısı"
                ) from exc
            normalized = normalize_trend_query(query)
            if not query or not normalized or normalized in seen:
                continue
            related = tuple(
                str(value).strip()
                for value in (row[9] if isinstance(row[9], list) else [])
                if str(value).strip()
            )
            items.append(
                TrendItem(
                    query=query,
                    search_volume=volume,
                    growth_percent=growth,
                    started_at=started_at,
                    ended_at=ended_at,
                    related_queries=related,
                )
            )
            seen.add(normalized)
        if not items:
            raise GoogleTrendsParseError("İş ve Finans kategorisinde trend bulunamadı")
        return items


def _timestamp_from_cell(value: Any, label: str) -> datetime:
    if not isinstance(value, list) or not value:
        raise GoogleTrendsParseError(f"Google Trends {label} zamanı bulunamadı")
    return datetime.fromtimestamp(int(value[0]), UTC).replace(tzinfo=None)


def run_google_trends(
    session_factory: sessionmaker[Session],
    collector: GoogleTrendsCollector | None = None,
) -> TrendRunOutcome:
    run_id = str(uuid4())
    captured_at = datetime.now(UTC).replace(tzinfo=None)
    with session_factory.begin() as session:
        session.add(
            TrendRun(
                id=run_id,
                captured_at=captured_at,
                status="running",
            )
        )

    try:
        items = (collector or GoogleTrendsCollector()).fetch()
        finished_at = datetime.now(UTC).replace(tzinfo=None)
        with session_factory.begin() as session:
            run = session.get(TrendRun, run_id)
            if run is None:  # pragma: no cover - database integrity guard
                raise RuntimeError("Google Trends çalışma kaydı kayboldu")
            for item in items:
                session.add(
                    TrendObservation(
                        run_id=run_id,
                        query=item.query,
                        query_normalized=normalize_trend_query(item.query),
                        search_volume=item.search_volume,
                        growth_percent=item.growth_percent,
                        started_at=item.started_at,
                        ended_at=item.ended_at,
                        status=item.status,
                        related_queries=list(item.related_queries),
                        captured_at=captured_at,
                    )
                )
            run.status = "success"
            run.items_found = len(items)
            run.finished_at = finished_at
        logger.info("Google Trends taraması tamamlandı: run_id=%s bulunan=%d", run_id, len(items))
        refresh_trend_scores(session_factory)
        return TrendRunOutcome(run_id=run_id, status="success", items_found=len(items))
    except Exception as exc:
        error_kind = type(exc).__name__
        error_message = str(exc)[:1000]
        with session_factory.begin() as session:
            run = session.get(TrendRun, run_id)
            if run is not None:
                run.status = "failed"
                run.error_kind = error_kind
                run.error_message = error_message
                run.finished_at = datetime.now(UTC).replace(tzinfo=None)
        logger.exception("Google Trends taraması başarısız: run_id=%s", run_id)
        return TrendRunOutcome(
            run_id=run_id,
            status="failed",
            items_found=0,
            error_kind=error_kind,
            error_message=error_message,
        )
