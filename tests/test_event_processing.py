from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app.collectors.base import BaseCollector, RawItem
from app.db.models import Event, EventDocument
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.collector_runner import CollectorRunner, SourceDefinition


class StaticCollector(BaseCollector):
    code = "static"

    def __init__(self, item: RawItem) -> None:
        self.item = item

    def fetch(self) -> list[RawItem]:
        return [self.item]


def test_related_documents_merge_and_score_uses_confirmation_and_urgency(
    tmp_path: Path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "events.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    deadline = (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    official_title = "Vergi Usul Kanunu Genel Tebliği (Sıra No: 580) yayımlandı"
    news_title = "Sıra No: 580 Vergi Usul Kanunu Genel Tebliği yürürlükte"

    runner.run(
        SourceDefinition(
            code="official",
            name="Resmî Kaynak",
            source_type="test",
            priority="P1",
            category="vergi",
        ),
        StaticCollector(
            RawItem(
                url="https://official.test/580",
                title=official_title,
                metadata={"deadline": deadline},
            )
        ),
    )
    runner.run(
        SourceDefinition(
            code="news",
            name="Haber Kaynağı",
            source_type="test",
            priority="P3",
            category="haber-sinyali",
        ),
        StaticCollector(RawItem(url="https://news.test/580", title=news_title)),
    )

    with session_factory() as session:
        events = session.scalars(select(Event)).all()
        links = session.scalars(select(EventDocument)).all()

    assert len(events) == 1
    assert len(links) == 2
    assert events[0].title == official_title
    assert events[0].source_count == 2
    assert events[0].document_count == 2
    assert events[0].score_components == {
        "source": 40,
        "topic": 16,
        "trend": 0,
        "urgency": 15,
        "confirmation": 5,
    }
    assert events[0].score == 76
    assert events[0].importance == "urgent"


def test_unrelated_titles_remain_separate_events(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "separate.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    definition = SourceDefinition(
        code="official",
        name="Resmî Kaynak",
        source_type="test",
        priority="P1",
        category="vergi",
    )

    for suffix, title in (
        ("kdv", "Katma Değer Vergisi oranlarında değişiklik"),
        ("sgk", "SGK prim teşviki başvuruları başladı"),
    ):
        runner.run(
            definition,
            StaticCollector(RawItem(url=f"https://example.test/{suffix}", title=title)),
        )

    with session_factory() as session:
        assert len(session.scalars(select(Event)).all()) == 2


def test_similar_decisions_from_same_source_do_not_merge(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "decisions.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    runner = CollectorRunner(session_factory)
    definition = SourceDefinition(
        code="aym_norm",
        name="AYM Kararları",
        source_type="test",
        priority="P2",
        category="yargi-kararlari",
    )

    for suffix, title in (
        ("1", "Anayasa Mahkemesinin E: 2026/46, K: 2026/145 Sayılı Kararı"),
        ("2", "Anayasa Mahkemesinin E: 2026/47, K: 2026/146 Sayılı Kararı"),
    ):
        runner.run(
            definition,
            StaticCollector(RawItem(url=f"https://aym.test/{suffix}", title=title)),
        )

    with session_factory() as session:
        assert len(session.scalars(select(Event)).all()) == 2
