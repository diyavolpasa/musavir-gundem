from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.db.models import Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.scheduler_service import build_scheduler, missed_source_entries
from app.source_catalog import build_collector, load_catalog, sync_catalog


def test_every_enabled_catalog_entry_builds_its_collector() -> None:
    for entry in load_catalog().values():
        if entry.definition.enabled:
            assert build_collector(entry).code == entry.definition.code


def test_enabled_sources_are_registered_once(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "scheduler.sqlite3")
    initialize_database(engine)
    scheduler = build_scheduler(create_session_factory(engine))

    jobs = scheduler.get_jobs()
    assert [job.id for job in jobs] == [
        "source:gib_duyuru",
        "source:gib_mevzuat",
        "source:mevzuat",
        "source:kvkk",
        "source:ticaret",
        "source:csgb_uigm",
        "source:iskur",
        "source:kosgeb",
        "source:tubitak",
        "source:sanayi_tesvik",
        "source:vdk_dijital",
        "source:aym_norm",
        "source:danistay_vergi",
        "source:kalkinma_destek",
        "source:gnews",
        "source:gnews_is",
        "source:meslek_medya",
        "source:ekonomi_basin",
        "source:tbmm_teklif",
        "source:gib_takvim",
        "source:ebelge",
        "source:edefter",
        "source:ebeyan",
        "source:resmi_gazete",
        "source:sgk_duyuru",
        "source:hmb",
        "source:tcmb_kur",
        "source:tcmb_faiz",
        "source:tuik_bulten",
        "source:tuik_takvim",
        "source:tbb_istatistik",
        "source:sbb",
        "source:muhasebat",
        "source:kgk",
        "source:turmob",
        "source:ismmmo",
        "source:asmmmo",
        "source:masak",
        "trends:business_finance",
        "maintenance:daily",
        "notifications:daily_digest",
    ]
    assert [job.name for job in jobs] == [
        "GİB Güncel Duyurular",
        "GİB Yeni Eklenen Mevzuat",
        "Mevzuat Bilgi Sistemi Yeni Kanunlar",
        "KVKK Duyuru ve Kurul Kararları",
        "Ticaret Bakanlığı Duyuruları",
        "ÇSGB Uluslararası İşgücü Duyuruları",
        "İŞKUR Teşvik ve Destek Duyuruları",
        "KOSGEB Destek ve Başvuru Duyuruları",
        "TÜBİTAK Sanayi ve KOBİ Destek Çağrıları",
        "Sanayi Bakanlığı Vergi ve Teşvik Duyuruları",
        "VDK Dijital Denetim Sistemleri",
        "AYM Vergi ve Muhasebe Norm Kararları",
        "Danıştay Vergi ve Muhasebe Kararları",
        "Kalkınma Ajansları Güncel Destekleri",
        "Google News Vergi ve Muhasebe Sinyalleri",
        "Google Haberler İş Gündemi",
        "Meslek Medyası Vergi ve Muhasebe Gündemi",
        "Ekonomi Basını Vergi ve Piyasa Gündemi",
        "TBMM Vergi ve SGK Kanun Teklifleri",
        "GİB Vergi Takvimi",
        "GİB e-Belge Sistem Duyuruları",
        "GİB e-Defter Duyuruları",
        "GİB e-Beyanname Sistem ve Sürüm Duyuruları",
        "T.C. Resmî Gazete",
        "SGK Duyuruları",
        "Hazine ve Maliye Bakanlığı",
        "TCMB Günlük Döviz Kurları",
        "TCMB Politika, Reeskont ve Avans Faizleri",
        "TÜİK Haber Bültenleri",
        "TÜİK Bülten Yayın Takvimi",
        "TBB Bankacılık İstatistikleri",
        "Strateji ve Bütçe Başkanlığı",
        "Muhasebat Genel Müdürlüğü",
        "KGK Duyuruları ve Standartlar",
        "TÜRMOB Sirküler ve Duyurular",
        "İSMMMO Mevzuat Sirkülerleri",
        "Ankara SMMMO Mevzuat Duyuruları",
        "MASAK Duyuru, Rehber ve Tebliğleri",
        "Google Trends — İş & Finans",
        "Günlük yedekleme ve veri bakımı",
        "Sabah gündem özeti",
    ]


def test_startup_catchup_only_selects_previously_run_missed_sources(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "catchup.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    sync_catalog(factory)
    with factory.begin() as session:
        gib = session.scalar(select(Source).where(Source.code == "gib_duyuru"))
        assert gib is not None
        gib.last_run_at = datetime(2026, 11, 2, 6, 0, tzinfo=UTC)

    missed = missed_source_entries(
        factory,
        now=datetime(2026, 11, 2, 11, 0, tzinfo=ZoneInfo("Europe/Istanbul")),
    )

    assert [entry.definition.code for entry in missed] == ["gib_duyuru"]

    with factory.begin() as session:
        gib = session.scalar(select(Source).where(Source.code == "gib_duyuru"))
        assert gib is not None
        gib.last_run_at = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)
    assert (
        missed_source_entries(
            factory,
            now=datetime(2026, 11, 2, 11, 0, tzinfo=ZoneInfo("Europe/Istanbul")),
        )
        == []
    )
