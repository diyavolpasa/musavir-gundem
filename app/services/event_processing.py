from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Document, Event, EventDocument, Source, TrendObservation

ISTANBUL = ZoneInfo("Europe/Istanbul")
_SPACE_RE = re.compile(r"\s+")
_PUNCTUATION_RE = re.compile(r"[^0-9a-zçğıöşü\s-]", re.IGNORECASE)
_REFERENCE_PATTERNS = (
    re.compile(r"\b\d{3,5}\s+sayılı\s+(?:kanun|karar)", re.IGNORECASE),
    re.compile(r"\bsıra\s+no\s*[:.]?\s*\d+[a-zçğıöşü/-]*", re.IGNORECASE),
    re.compile(r"\b(?:esas|karar)\s+no\s*[:.]?\s*[0-9/.-]+", re.IGNORECASE),
    re.compile(r"\b(?:tebliğ|genelge)\s+no\s*[:.]?\s*[0-9/.-]+", re.IGNORECASE),
    re.compile(
        r"\be\s*[:.]?\s*[0-9/.-]+\s*,?\s*k\s*[:.]?\s*[0-9/.-]+",
        re.IGNORECASE,
    ),
    re.compile(r"\b[0-9/.-]+\s+başvuru\s+numaralı", re.IGNORECASE),
)
_STOP_WORDS = frozenset(
    {
        "aciklandi",
        "açıklandı",
        "ait",
        "basin",
        "basın",
        "bir",
        "bu",
        "da",
        "de",
        "duyuru",
        "duyurusu",
        "icin",
        "için",
        "ile",
        "iliskin",
        "ilişkin",
        "karar",
        "konulu",
        "resmi",
        "resmî",
        "son",
        "tarihli",
        "ve",
        "yayinlandi",
        "yayımlandı",
        "yeni",
    }
)


def _config_path(filename: str) -> Path:
    return Path(__file__).resolve().parents[2] / "config" / filename


@lru_cache(maxsize=4)
def _load_yaml(filename: str) -> dict[str, Any]:
    raw = yaml.safe_load(_config_path(filename).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{filename} bir nesne içermeli")
    return raw


def normalize_event_title(value: str) -> str:
    translated = value.translate(str.maketrans({"I": "ı", "İ": "i"})).lower()
    translated = translated.replace("–", "-").replace("—", "-")
    return _SPACE_RE.sub(" ", _PUNCTUATION_RE.sub(" ", translated)).strip()


def title_tokens(value: str) -> frozenset[str]:
    return frozenset(
        token
        for token in normalize_event_title(value).split()
        if len(token) >= 3 and token not in _STOP_WORDS and not token.isdigit()
    )


def extract_reference_keys(value: str) -> list[str]:
    normalized = normalize_event_title(value)
    keys = {
        _SPACE_RE.sub(" ", match.group(0)).strip()
        for pattern in _REFERENCE_PATTERNS
        for match in pattern.finditer(normalized)
    }
    return sorted(keys)


def token_similarity(left: str, right: str) -> int:
    left_tokens = title_tokens(left)
    right_tokens = title_tokens(right)
    if not left_tokens or not right_tokens:
        return 0
    common = left_tokens & right_tokens
    if len(common) < 2:
        return 0
    return round(100 * len(common) / min(len(left_tokens), len(right_tokens)))


def classify_event(text: str, fallback: str = "genel") -> tuple[str, int]:
    normalized = normalize_event_title(text)
    categories = _load_yaml("keywords.yaml").get("categories", {})
    best_category = fallback
    best_score = 0
    for category, options in categories.items():
        if not isinstance(options, dict):
            continue
        terms = options.get("terms", [])
        matches = sum(
            1 for term in terms if normalize_event_title(str(term)) in normalized
        )
        if not matches:
            continue
        weight = min(int(options.get("weight", 0)), 20)
        score = min(20, weight + max(0, matches - 1) * 2)
        if score > best_score:
            best_category = str(category)
            best_score = score
    return best_category, best_score


def _as_naive_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _metadata_date(metadata: dict[str, Any], *names: str) -> date | None:
    for name in names:
        raw = metadata.get(name)
        if not raw:
            continue
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            continue
    return None


def _find_matching_event(
    session: Session,
    *,
    document: Document,
    source: Source,
    normalized_title: str,
    category: str,
    ref_keys: list[str],
) -> tuple[Event | None, int, str]:
    published = _as_naive_utc(document.published_at or document.fetched_at)
    candidates = session.scalars(
        select(Event).where(
            Event.last_seen_at >= published - timedelta(days=14),
            Event.first_seen_at <= published + timedelta(days=14),
        )
    ).all()
    best: Event | None = None
    best_similarity = 0
    best_reason = "new_event"
    incoming_refs = set(ref_keys)
    for candidate in candidates:
        similarity = token_similarity(normalized_title, candidate.normalized_title)
        shared_refs = incoming_refs & set(candidate.ref_keys or [])
        candidate_refs = set(candidate.ref_keys or [])
        same_category = candidate.category == category
        matched = False
        reason = "title_similarity"
        if not shared_refs and not (same_category and similarity >= 78):
            continue
        candidate_source_ids = set(
            session.scalars(
                select(Document.source_id)
                .join(EventDocument, EventDocument.document_id == Document.id)
                .where(EventDocument.event_id == candidate.id)
            ).all()
        )
        if source.id in candidate_source_ids and source.code != "tcmb_kur":
            continue
        if shared_refs and similarity >= 45:
            matched = True
            similarity = max(similarity, 92)
            reason = "reference_key"
        elif same_category and similarity >= 78:
            if incoming_refs and candidate_refs:
                continue
            matched = True
        if matched and similarity > best_similarity:
            best = candidate
            best_similarity = similarity
            best_reason = reason
    return best, best_similarity, best_reason


def attach_document_to_event(
    session: Session,
    document: Document,
    source: Source,
    *,
    refresh: bool = True,
) -> Event:
    existing_link = session.scalar(
        select(EventDocument).where(EventDocument.document_id == document.id)
    )
    if existing_link is not None:
        event = session.get(Event, existing_link.event_id)
        assert event is not None
        if refresh:
            _refresh_event(session, event)
        return event

    combined_text = f"{document.title} {document.summary_one_line or ''}"
    normalized_title = normalize_event_title(document.title)
    category, _topic_score = classify_event(combined_text, source.category)
    ref_keys = extract_reference_keys(combined_text)
    event, similarity, reason = _find_matching_event(
        session,
        document=document,
        source=source,
        normalized_title=normalized_title,
        category=category,
        ref_keys=ref_keys,
    )
    seen_at = _as_naive_utc(document.fetched_at)
    published_at = _as_naive_utc(document.published_at or document.fetched_at)
    if event is None:
        event = Event(
            event_key=sha256(f"document:{document.id}:{document.url_hash}".encode()).hexdigest(),
            title=document.title,
            normalized_title=normalized_title,
            category=category,
            ref_keys=ref_keys,
            primary_document_id=document.id,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
            published_at=published_at,
        )
        session.add(event)
        session.flush()
        similarity = 100
        reason = "new_event"
    session.add(
        EventDocument(
            event_id=event.id,
            document_id=document.id,
            similarity=similarity,
            match_reason=reason,
        )
    )
    session.flush()
    if refresh:
        _refresh_event(session, event)
    return event


def _refresh_event(session: Session, event: Event) -> None:
    rows = session.execute(
        select(Document, Source)
        .join(EventDocument, EventDocument.document_id == Document.id)
        .join(Source, Source.id == Document.source_id)
        .where(EventDocument.event_id == event.id)
    ).all()
    if not rows:
        return

    scoring = _load_yaml("scoring.yaml")
    priority_scores = scoring.get("source_priority", {"P1": 40, "P2": 25, "P3": 10})
    ranked = sorted(
        rows,
        key=lambda row: (
            int(priority_scores.get(row.Source.priority, 0)),
            _as_naive_utc(row.Document.published_at or row.Document.fetched_at),
        ),
        reverse=True,
    )
    primary_document, primary_source = ranked[0]
    source_codes = {row.Source.code for row in rows}
    combined_text = " ".join(
        f"{row.Document.title} {row.Document.summary_one_line or ''}" for row in rows
    )
    category, topic_score = classify_event(combined_text, primary_source.category)
    source_score = max(int(priority_scores.get(row.Source.priority, 0)) for row in rows)
    extra_sources = max(0, len(source_codes) - 1)
    confirmation_score = min(
        int(scoring.get("confirmation_max", 10)),
        extra_sources * int(scoring.get("confirmation_per_extra_source", 5)),
    )

    today = datetime.now(ISTANBUL).date()
    relevant_dates = [
        deadline
        for row in rows
        if (
            deadline := _metadata_date(
                row.Document.item_metadata or {},
                "deadline",
                "effective_date",
                "application_deadline",
            )
        )
        is not None
        and deadline >= today
    ]
    urgency_score = 0
    if relevant_dates:
        days = (min(relevant_dates) - today).days
        urgency = scoring.get("urgency", {})
        if days <= 7:
            urgency_score = int(urgency.get("within_7_days", 15))
        elif days <= 30:
            urgency_score = int(urgency.get("within_30_days", 8))

    normalized_event_text = normalize_event_title(combined_text)
    trend_score = 0
    recent_trends = session.scalars(
        select(TrendObservation)
        .where(TrendObservation.captured_at >= datetime.now(UTC) - timedelta(days=2))
        .order_by(TrendObservation.captured_at.desc())
        .limit(100)
    ).all()
    if any(
        len(observation.query_normalized) >= 4
        and observation.query_normalized in normalized_event_text
        for observation in recent_trends
    ):
        trend_score = int(scoring.get("trend_signal_max", 15))

    components = {
        "source": source_score,
        "topic": min(topic_score, int(scoring.get("topic_relevance_max", 20))),
        "trend": trend_score,
        "urgency": urgency_score,
        "confirmation": confirmation_score,
    }
    score = min(100, sum(components.values()))
    thresholds = scoring.get("thresholds", {})
    urgent_threshold = int(thresholds.get("urgent", 70))
    important_threshold = int(thresholds.get("important", 40))

    event.title = primary_document.title
    event.normalized_title = normalize_event_title(primary_document.title)
    event.category = category
    event.ref_keys = sorted(
        {
            key
            for row in rows
            for key in extract_reference_keys(
                f"{row.Document.title} {row.Document.summary_one_line or ''}"
            )
        }
    )
    event.primary_document_id = primary_document.id
    event.document_count = len(rows)
    event.source_count = len(source_codes)
    event.first_seen_at = min(_as_naive_utc(row.Document.fetched_at) for row in rows)
    event.last_seen_at = max(_as_naive_utc(row.Document.fetched_at) for row in rows)
    event.published_at = max(
        _as_naive_utc(row.Document.published_at or row.Document.fetched_at) for row in rows
    )
    event.score = score
    event.score_components = components
    event.importance = (
        "urgent"
        if score >= urgent_threshold
        else "important"
        if score >= important_threshold
        else "monitor"
    )


def synchronize_events(session_factory: sessionmaker[Session]) -> int:
    """Attach previously unseen documents and refresh event scores idempotently."""

    processed = 0
    with session_factory.begin() as session:
        touched_event_ids: set[int] = set()
        rows = session.execute(
            select(Document, Source)
            .join(Source, Source.id == Document.source_id)
            .outerjoin(EventDocument, EventDocument.document_id == Document.id)
            .where(EventDocument.id.is_(None), Source.source_type != "demo")
            .order_by(Document.published_at, Document.id)
        ).all()
        for document, source in rows:
            event = attach_document_to_event(session, document, source, refresh=False)
            touched_event_ids.add(event.id)
            processed += 1
        for event_id in touched_event_ids:
            event = session.get(Event, event_id)
            if event is not None:
                _refresh_event(session, event)
    return processed


def rebuild_events(session_factory: sessionmaker[Session]) -> int:
    """Rebuild all derived event data without changing the underlying documents."""

    with session_factory.begin() as session:
        session.execute(delete(EventDocument))
        session.execute(delete(Event))
    return synchronize_events(session_factory)


def refresh_trend_scores(session_factory: sessionmaker[Session]) -> int:
    """Refresh only events affected by the newest Trends snapshot."""

    refreshed = 0
    cutoff = datetime.now(UTC) - timedelta(days=2)
    with session_factory.begin() as session:
        queries = {
            item
            for item in session.scalars(
                select(TrendObservation.query_normalized).where(
                    TrendObservation.captured_at >= cutoff
                )
            ).all()
            if len(item) >= 4
        }
        for event in session.scalars(select(Event)).all():
            had_trend_score = int((event.score_components or {}).get("trend", 0)) > 0
            has_current_match = any(query in event.normalized_title for query in queries)
            if had_trend_score or has_current_match:
                _refresh_event(session, event)
                refreshed += 1
    return refreshed


def event_count(session: Session) -> int:
    return session.scalar(select(func.count(Event.id))) or 0
