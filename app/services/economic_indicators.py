from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

from app.collectors.base import RawItem
from app.collectors.tcmb_exchange_rates import TcmbExchangeRateCollector
from app.collectors.tcmb_interest_rates import TcmbInterestRateCollector
from app.collectors.tuik_press_releases import TuikPressReleaseCollector

ISTANBUL = ZoneInfo("Europe/Istanbul")
CACHE_TTL = timedelta(minutes=30)
INFLATION_TERMS = ("tüketici fiyat endeksi", "tüfe")


@dataclass(frozen=True, slots=True)
class EconomicIndicatorSnapshot:
    fetched_at: datetime
    exchange_date: str | None
    exchange_rates: tuple[dict[str, Any], ...]
    policy: dict[str, Any] | None
    rediscount: dict[str, Any] | None
    inflation: dict[str, Any] | None
    errors: tuple[str, ...]


_cache_lock = Lock()
_cached_snapshot: EconomicIndicatorSnapshot | None = None


def get_economic_indicators(*, force: bool = False) -> EconomicIndicatorSnapshot:
    global _cached_snapshot
    now = datetime.now(ISTANBUL)
    with _cache_lock:
        if (
            not force
            and _cached_snapshot is not None
            and now - _cached_snapshot.fetched_at < CACHE_TTL
        ):
            return _cached_snapshot
        snapshot = _load_snapshot(now=now)
        _cached_snapshot = snapshot
        return snapshot


def clear_indicator_cache() -> None:
    global _cached_snapshot
    with _cache_lock:
        _cached_snapshot = None


def _load_snapshot(
    *,
    now: datetime,
    exchange_loader: Callable[[], list[RawItem]] | None = None,
    interest_loader: Callable[[], list[RawItem]] | None = None,
    inflation_loader: Callable[[], list[RawItem]] | None = None,
) -> EconomicIndicatorSnapshot:
    errors: list[str] = []
    exchange_date: str | None = None
    exchange_rates: tuple[dict[str, Any], ...] = ()
    policy: dict[str, Any] | None = None
    rediscount: dict[str, Any] | None = None
    inflation: dict[str, Any] | None = None

    try:
        items = (exchange_loader or TcmbExchangeRateCollector().fetch)()
        if items:
            metadata = items[0].metadata
            exchange_date = str(metadata.get("bulletin_date") or "") or None
            rates = metadata.get("rates") or {}
            exchange_rates = tuple(
                {
                    "code": code,
                    "name": rates[code].get("name"),
                    "unit": rates[code].get("unit", 1),
                    "buying": rates[code].get("forex_buying"),
                    "selling": rates[code].get("forex_selling"),
                    "url": items[0].url,
                }
                for code in ("USD", "EUR", "GBP")
                if code in rates
            )
    except Exception as exc:
        errors.append(f"TCMB döviz kurları alınamadı: {exc}")

    try:
        for item in (interest_loader or TcmbInterestRateCollector().fetch)():
            metadata = item.metadata
            if "policy_rate" in metadata:
                policy = {
                    "rate": metadata.get("policy_rate"),
                    "lending": metadata.get("overnight_lending_rate"),
                    "borrowing": metadata.get("overnight_borrowing_rate"),
                    "date": metadata.get("decision_date"),
                    "url": item.url,
                }
            if "rediscount_rate" in metadata:
                rediscount = {
                    "rate": metadata.get("rediscount_rate"),
                    "advance": metadata.get("advance_rate"),
                    "date": metadata.get("effective_date"),
                    "url": item.url,
                }
    except Exception as exc:
        errors.append(f"TCMB faiz oranları alınamadı: {exc}")

    try:
        releases = (inflation_loader or TuikPressReleaseCollector(max_items=50).fetch)()
        item = next(
            (
                candidate
                for candidate in releases
                if any(term in candidate.title.casefold() for term in INFLATION_TERMS)
            ),
            None,
        )
        if item is not None:
            inflation = {
                "title": item.title,
                "period": item.metadata.get("period"),
                "date": item.published_at,
                "url": item.url,
            }
    except Exception as exc:
        errors.append(f"TÜİK enflasyon bülteni alınamadı: {exc}")

    return EconomicIndicatorSnapshot(
        fetched_at=now,
        exchange_date=exchange_date,
        exchange_rates=exchange_rates,
        policy=policy,
        rediscount=rediscount,
        inflation=inflation,
        errors=tuple(errors),
    )
