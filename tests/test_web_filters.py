from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Document, Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.services.manual_scan import ManualScanSnapshot
from app.web.app import ISTANBUL, create_app, schedule_label


def make_client(tmp_path: Path) -> TestClient:
    engine = create_sqlite_engine(tmp_path / "web.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    now_local = datetime.now(ISTANBUL)
    today_utc = now_local.astimezone(UTC).replace(tzinfo=None)
    old_utc = today_utc - timedelta(days=10)

    with session_factory.begin() as session:
        gib = Source(
            code="gib_duyuru",
            name="GİB Güncel Duyurular",
            source_type="test",
            enabled=True,
        )
        other = Source(code="other", name="Diğer Kaynak", source_type="test", enabled=True)
        tcmb = Source(
            code="tcmb_kur",
            name="TCMB Günlük Döviz Kurları",
            source_type="test",
            enabled=True,
        )
        calendar = Source(
            code="tuik_takvim",
            name="TÜİK Bülten Yayın Takvimi",
            source_type="tuik_release_calendar_api",
            enabled=True,
        )
        fiscal_calendar = Source(
            code="gib_takvim",
            name="GİB Vergi Takvimi",
            source_type="gib_tax_calendar_api",
            enabled=True,
        )
        business_news = Source(
            code="gnews_is",
            name="Google Haberler İş Gündemi",
            source_type="google_news_topic_rss",
            enabled=True,
        )
        session.add_all([gib, other, tcmb, calendar, fiscal_calendar, business_news])
        session.flush()
        for source, url, title, published_at in (
            (gib, "https://example.test/today", "Bugünkü GİB kaydı", today_utc),
            (gib, "https://example.test/old", "Eski GİB kaydı", old_utc),
            (other, "https://example.test/other", "Diğer kaynak kaydı", today_utc),
            (
                calendar,
                "https://example.test/calendar-today",
                "Takvim: Bugün yayımlanacak bülten",
                today_utc,
            ),
            (
                calendar,
                "https://example.test/calendar",
                "Takvim: Yaklaşan TÜİK bülteni",
                today_utc + timedelta(days=1),
            ),
        ):
            session.add(
                Document(
                    source_id=source.id,
                    url=url,
                    url_hash=sha256(url.encode()).hexdigest(),
                    title=title,
                    published_at=published_at,
                    fetched_at=today_utc,
                    item_metadata={},
                )
            )
        fiscal_url = "https://example.test/fiscal-calendar"
        fiscal_deadline = now_local.date() + timedelta(days=5)
        session.add(
            Document(
                source_id=fiscal_calendar.id,
                url=fiscal_url,
                url_hash=sha256(fiscal_url.encode()).hexdigest(),
                title="Katma Değer Vergisinin Beyan ve Ödemesi",
                summary_one_line="İlgili döneme ait KDV beyannamesi ve ödemesi",
                published_at=datetime.combine(
                    fiscal_deadline,
                    datetime.min.time(),
                    tzinfo=ISTANBUL,
                )
                .astimezone(UTC)
                .replace(tzinfo=None),
                fetched_at=today_utc,
                item_metadata={
                    "start_date": (now_local.date() - timedelta(days=2)).isoformat(),
                    "deadline": fiscal_deadline.isoformat(),
                    "subject": "Beyan ve Ödeme",
                    "tax_type": "Katma Değer Vergisi",
                    "period": "Eylül 2026 Dönemi",
                },
            )
        )
        business_url = "https://news.google.com/rss/articles/business-one"
        session.add(
            Document(
                source_id=business_news.id,
                url=business_url,
                url_hash=sha256(business_url.encode()).hexdigest(),
                title="Bankacılık sektöründe yeni dönem",
                summary_one_line="Google Haberler İş · Ekonomi Gazetesi",
                published_at=today_utc,
                fetched_at=today_utc,
                item_metadata={"publisher": "Ekonomi Gazetesi", "is_news": True},
            )
        )
        for suffix, title, start_offset, deadline_offset in (
            ("ongoing", "Devam eden e-Defter süreci", -2, 10),
            ("upcoming", "Yaklaşan geçici vergi süreci", 7, 12),
        ):
            item_url = f"https://example.test/fiscal-calendar-{suffix}"
            item_deadline = now_local.date() + timedelta(days=deadline_offset)
            session.add(
                Document(
                    source_id=fiscal_calendar.id,
                    url=item_url,
                    url_hash=sha256(item_url.encode()).hexdigest(),
                    title=title,
                    published_at=datetime.combine(
                        item_deadline,
                        datetime.min.time(),
                        tzinfo=ISTANBUL,
                    )
                    .astimezone(UTC)
                    .replace(tzinfo=None),
                    fetched_at=today_utc,
                    item_metadata={
                        "start_date": (
                            now_local.date() + timedelta(days=start_offset)
                        ).isoformat(),
                        "deadline": item_deadline.isoformat(),
                        "subject": "Bildirim",
                        "tax_type": "Vergi Usul Kanunu",
                        "period": "Test Dönemi",
                    },
                )
            )
    return TestClient(create_app(session_factory, auth_enabled=False))


def test_today_page_only_shows_today_and_supports_source_filter(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Bugünkü GİB kaydı" in page.text
        assert "Diğer kaynak kaydı" in page.text
        assert "Eski GİB kaydı" not in page.text
        assert "logos/gib.svg" in page.text

        filtered = client.get("/", params={"source": "gib_duyuru"})
        assert "Bugünkü GİB kaydı" in filtered.text
        assert "Diğer kaynak kaydı" not in filtered.text


def test_calendar_sources_can_be_hidden_from_today_and_archive(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        today = client.get("/")
        assert "Takvim: Bugün yayımlanacak bülten" in today.text
        assert "Takvimleri kapat" in today.text

        hidden_today = client.get("/", params={"hide_calendars": "true"})
        assert "Takvim: Bugün yayımlanacak bülten" not in hidden_today.text
        assert "Bugünkü GİB kaydı" in hidden_today.text
        assert "Takvimleri göster" in hidden_today.text

        hidden_archive = client.get(
            "/items",
            params={"hide_calendars": "true"},
        )
        assert "Takvim: Bugün yayımlanacak bülten" not in hidden_archive.text
        assert "Bugünkü GİB kaydı" in hidden_archive.text
        assert "Takvimleri göster" in hidden_archive.text

        blank_dates = client.get(
            "/items",
            params={
                "date_from": "",
                "date_to": "",
                "hide_calendars": "true",
            },
        )
        assert blank_dates.status_code == 200
        assert "Takvim: Bugün yayımlanacak bülten" not in blank_dates.text
        assert "Bugünkü GİB kaydı" in blank_dates.text


def test_archive_filters_inclusive_date_range(tmp_path: Path) -> None:
    old_day = (datetime.now(ISTANBUL) - timedelta(days=10)).date().isoformat()
    with make_client(tmp_path) as client:
        page = client.get(
            "/items",
            params={"date_from": old_day, "date_to": old_day, "source": "gib_duyuru"},
        )
        assert page.status_code == 200
        assert "Eski GİB kaydı" in page.text
        assert "Bugünkü GİB kaydı" not in page.text


def test_source_filter_supports_multiple_checkbox_values(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get(
            "/items",
            params=[("source", "gib_duyuru"), ("source", "other")],
        )

        assert page.status_code == 200
        assert "Bugünkü GİB kaydı" in page.text
        assert "Diğer kaynak kaydı" in page.text
        assert 'value="gib_duyuru" checked' in page.text
        assert 'value="other" checked' in page.text
        assert "2 kaynak seçildi" in page.text


def test_calendar_page_shows_future_events_without_polluting_archive(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        calendar = client.get("/publication-calendar")
        assert calendar.status_code == 200
        assert "Takvim: Yaklaşan TÜİK bülteni" in calendar.text
        assert "logos/tuik.svg" in calendar.text

        archive = client.get("/items")
        assert archive.status_code == 200
        assert "Takvim: Yaklaşan TÜİK bülteni" not in archive.text


def test_financial_calendar_shows_ranges_and_filters(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get("/calendar")
        filtered = client.get(
            "/calendar",
            params={"tax_type": "Katma Değer Vergisi", "status": "active"},
        )

    assert page.status_code == 200
    assert "Mali Takvim" in page.text
    assert "Katma Değer Vergisinin Beyan ve Ödemesi" in page.text
    assert "Devam ediyor" in page.text
    assert "Süreç:" in page.text
    assert filtered.status_code == 200
    assert "Katma Değer Vergisi" in filtered.text


def test_visual_calendar_day_orders_deadline_active_and_upcoming(tmp_path: Path) -> None:
    selected_day = (datetime.now(ISTANBUL).date() + timedelta(days=5)).isoformat()
    with make_client(tmp_path) as client:
        page = client.get("/calendar", params={"day": selected_day})

    assert page.status_code == 200
    assert "İncelemek için bir güne tıklayın" in page.text
    assert "Seçilen gün son tarih" in page.text
    assert "Seçilen gün devam ediyor" in page.text
    assert "Daha sonra başlayacak" in page.text
    assert page.text.index("Son günü seçilen tarih olanlar") < page.text.index(
        "Seçilen tarihte devam edenler"
    )
    assert page.text.index("Seçilen tarihte devam edenler") < page.text.index(
        "Seçilen tarihten sonra başlayacaklar"
    )


def test_sources_page_is_available(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get("/sources")
        assert page.status_code == 200
        assert "GİB Güncel Duyurular" in page.text
        assert "TCMB Günlük Döviz Kurları" in page.text
        assert "logos/tcmb.svg" in page.text
        assert "Seçili kaynakları tara" in page.text
        assert "Tüm etkin kaynaklar" in page.text


def test_general_search_matches_titles_and_filters_sources(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get("/search", params={"q": "bugünkü"})
        filtered = client.get(
            "/search",
            params={"q": "bugünkü", "source": "gib_duyuru"},
        )

    assert page.status_code == 200
    assert "Bugünkü GİB kaydı" in page.text
    assert "Genel Arama" in page.text
    assert filtered.status_code == 200
    assert "Bugünkü GİB kaydı" in filtered.text
    assert "Diğer kaynak kaydı" not in filtered.text


def test_business_news_has_independent_searchable_archive(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        page = client.get("/business-news")
        filtered = client.get(
            "/business-news",
            params={"q": "bankacılık", "publisher": "Ekonomi Gazetesi"},
        )
        today = client.get("/")
        archive = client.get("/items")

    assert page.status_code == 200
    assert "Google Haberler — İş" in page.text
    assert "Bankacılık sektöründe yeni dönem" in page.text
    assert "Ekonomi Gazetesi" in filtered.text
    assert "Bankacılık sektöründe yeni dönem" not in today.text
    assert "Bankacılık sektöründe yeni dönem" not in archive.text


def test_source_settings_can_disable_and_change_schedule(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        changed = client.post(
            "/sources/gib_duyuru/settings",
            data={"schedule_preset": "manual"},
            follow_redirects=False,
        )
        page = client.get("/sources")

    assert changed.status_code == 303
    assert changed.headers["location"] == "/sources?settings=updated"
    assert "GİB Güncel Duyurular" in page.text
    assert "P2 · Kapalı" in page.text
    assert "Mevcut: Yalnızca manuel" in page.text


def test_custom_schedule_preset_can_be_created_and_applied(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        created = client.post(
            "/schedule-presets",
            data={
                "name": "Yoğun takip",
                "day_mon": "1",
                "day_wed": "1",
                "day_fri": "1",
                "hours": "8-20/3",
                "minute": "15",
            },
            follow_redirects=False,
        )
        preset_page = client.get("/sources")
        applied = client.post(
            "/sources/gib_duyuru/settings",
            data={"enabled": "on", "schedule_preset": "preset:1"},
            follow_redirects=False,
        )
        source_page = client.get("/sources")

    assert created.status_code == 303
    assert "Yoğun takip" in preset_page.text
    assert "Pazartesi, Çarşamba, Cuma · 3 saatte bir · 08:15–20:15" in preset_page.text
    assert applied.status_code == 303
    assert (
        "Mevcut: Pazartesi, Çarşamba, Cuma · 3 saatte bir · 08:15–20:15"
        in source_page.text
    )


def test_custom_schedule_rejects_invalid_hours(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        response = client.post(
            "/schedule-presets",
            data={"name": "Bozuk", "days": "every_day", "hours": "25", "minute": "0"},
        )

    assert response.status_code == 400


def test_manual_scan_action_starts_background_scan(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "manual-web.sqlite3")
    initialize_database(engine)
    session_factory = create_session_factory(engine)

    class FakeManualScan:
        started = False

        def start(self) -> bool:
            self.started = True
            return True

        def snapshot(self) -> ManualScanSnapshot:
            return ManualScanSnapshot()

    manual_scan = FakeManualScan()
    app = create_app(
        session_factory,
        manual_scan_service=manual_scan,  # type: ignore[arg-type]
        auth_enabled=False,
    )
    with TestClient(app) as client:
        response = client.post("/actions/collect-all", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/sources?scan=started"
    assert manual_scan.started is True


def test_schedule_labels_are_human_readable() -> None:
    assert schedule_label("0 8-20/2 * * *") == "2 saatte bir · 08:00–20:00"
    assert schedule_label("15 0,6,12,18 * * *") == (
        "Günde 4 kez · 00:15, 06:15, 12:15 ve 18:15"
    )
    assert schedule_label("45 15 * * 1-5") == "İş günleri · 15:45"
    assert schedule_label("5 10,16 * * 1-5") == "İş günleri · 10:05 ve 16:05"

