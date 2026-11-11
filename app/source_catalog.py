from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.collectors.asmmmo_updates import AsmmmoUpdatesCollector
from app.collectors.aym_norm_decisions import AymNormDecisionsCollector
from app.collectors.base import BaseCollector
from app.collectors.csgb_uigm_updates import CsgbUigmUpdatesCollector
from app.collectors.danistay_tax_decisions import DanistayTaxDecisionsCollector
from app.collectors.development_agency_supports import DevelopmentAgencySupportsCollector
from app.collectors.economy_press import EconomyPressCollector
from app.collectors.gib_announcements import GibAnnouncementsCollector
from app.collectors.gib_edeclaration import GibEdeclarationCollector
from app.collectors.gib_edocument import GibEdocumentCollector
from app.collectors.gib_eledger import GibEledgerCollector
from app.collectors.gib_legislation import GibLegislationCollector
from app.collectors.gib_tax_calendar import GibTaxCalendarCollector
from app.collectors.google_news_signals import (
    GoogleNewsBusinessTopicCollector,
    GoogleNewsSignalsCollector,
)
from app.collectors.hmb_announcements import HmbAnnouncementsCollector
from app.collectors.iskur_updates import IskurUpdatesCollector
from app.collectors.ismmmo_circulars import IsmmmoCircularsCollector
from app.collectors.kgk_updates import KgkUpdatesCollector
from app.collectors.kosgeb_updates import KosgebUpdatesCollector
from app.collectors.kvkk_updates import KvkkUpdatesCollector
from app.collectors.masak_updates import MasakUpdatesCollector
from app.collectors.mevzuat_updates import MevzuatUpdatesCollector
from app.collectors.muhasebat_updates import MuhasebatUpdatesCollector
from app.collectors.professional_media import ProfessionalMediaCollector
from app.collectors.resmi_gazete import ResmiGazeteCollector
from app.collectors.sanayi_incentives import SanayiIncentivesCollector
from app.collectors.sbb_updates import SbbUpdatesCollector
from app.collectors.sgk_announcements import SgkAnnouncementsCollector
from app.collectors.tbb_statistical_reports import TbbStatisticalReportsCollector
from app.collectors.tbmm_proposals import TbmmProposalsCollector
from app.collectors.tcmb_exchange_rates import TcmbExchangeRateCollector
from app.collectors.tcmb_interest_rates import TcmbInterestRateCollector
from app.collectors.ticaret_updates import TicaretUpdatesCollector
from app.collectors.tubitak_updates import TubitakUpdatesCollector
from app.collectors.tuik_press_releases import TuikPressReleaseCollector
from app.collectors.tuik_release_calendar import TuikReleaseCalendarCollector
from app.collectors.turmob_updates import TurmobUpdatesCollector
from app.collectors.vdk_digital_updates import VdkDigitalUpdatesCollector
from app.db.models import Source
from app.services.collector_runner import SourceDefinition


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    definition: SourceDefinition
    options: dict[str, Any]


def default_catalog_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "sources.yaml"


def load_catalog(path: Path | None = None) -> dict[str, CatalogEntry]:
    source_path = path or default_catalog_path()
    raw = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("sources.yaml bir liste içermeli")
    catalog: dict[str, CatalogEntry] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Her kaynak kaydı bir nesne olmalı")
        code = str(item.get("code", "")).strip()
        name = str(item.get("name", "")).strip()
        source_type = str(item.get("type", "")).strip()
        if not code or not name or not source_type:
            raise ValueError("Kaynak kaydında code, name ve type zorunlu")
        if code in catalog:
            raise ValueError(f"Tekrarlanan kaynak kodu: {code}")
        schedule = item.get("schedule")
        if isinstance(schedule, str) and schedule.endswith(" * * 1-5"):
            schedule = schedule.removesuffix("1-5") + "mon-fri"
        definition = SourceDefinition(
            code=code,
            name=name,
            source_type=source_type,
            priority=str(item.get("priority", "P2")),
            category=str(item.get("category", "genel")),
            enabled=bool(item.get("enabled", True)),
            schedule=schedule,
            empty_result_policy=str(item.get("empty_result_policy", "ignore")),
            alert_after_failures=int(item.get("alert_after_failures", 3)),
            alert_after_empty_runs=int(item.get("alert_after_empty_runs", 3)),
            persist_items=bool(item.get("persist_items", True)),
        )
        catalog[code] = CatalogEntry(definition=definition, options=dict(item))
    return catalog


def build_collector(entry: CatalogEntry) -> BaseCollector:
    if entry.definition.source_type == "gib_announcements_api":
        return GibAnnouncementsCollector(
            page_size=int(entry.options.get("page_size", 20)),
            api_url=str(entry.options.get("api_url")),
        )
    if entry.definition.source_type == "gib_edocument_api":
        return GibEdocumentCollector(
            page_size=int(entry.options.get("page_size", 100)),
            api_url=str(entry.options.get("api_url")),
        )
    if entry.definition.source_type == "gib_edeclaration_api":
        return GibEdeclarationCollector(
            page_size=int(entry.options.get("page_size", 150)),
            api_url=str(entry.options.get("api_url")),
        )
    if entry.definition.source_type == "gib_eledger_api":
        announcement_types = tuple(
            int(value) for value in entry.options.get("announcement_types", [0, 2])
        )
        return GibEledgerCollector(
            page_size=int(entry.options.get("page_size", 200)),
            api_url=str(entry.options.get("api_url")),
            announcement_types=announcement_types,
        )
    if entry.definition.source_type == "gib_legislation_api":
        return GibLegislationCollector(api_url=str(entry.options.get("api_url")))
    if entry.definition.source_type == "gib_tax_calendar_api":
        return GibTaxCalendarCollector(
            api_url=str(entry.options.get("api_url")),
            window_days=int(entry.options.get("window_days", 45)),
            whole_year=bool(entry.options.get("whole_year", False)),
            page_size=int(entry.options.get("page_size", 100)),
        )
    if entry.definition.source_type == "resmi_gazete_html":
        return ResmiGazeteCollector(
            root_url=str(entry.options.get("root_url")),
            max_mukerrer=int(entry.options.get("max_mukerrer", 10)),
        )
    if entry.definition.source_type == "sgk_announcements_html":
        return SgkAnnouncementsCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 10)),
        )
    if entry.definition.source_type == "tcmb_exchange_rates_xml":
        return TcmbExchangeRateCollector(
            xml_url=str(entry.options.get("xml_url")),
            max_stale_days=int(entry.options.get("max_stale_days", 10)),
        )
    if entry.definition.source_type == "tcmb_interest_rates_html":
        return TcmbInterestRateCollector(
            policy_archive_url=str(entry.options.get("policy_archive_url")),
            rediscount_url=str(entry.options.get("rediscount_url")),
        )
    if entry.definition.source_type == "ticaret_updates_html":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return TicaretUpdatesCollector(
            home_url=str(entry.options.get("home_url")),
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "csgb_uigm_updates_html":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return CsgbUigmUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 20)),
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "iskur_updates_html":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return IskurUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            page_count=int(entry.options.get("page_count", 2)),
            max_items=int(entry.options.get("max_items", 20)),
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "kosgeb_updates_html":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        excluded_categories = tuple(
            str(value)
            for value in entry.options.get("excluded_categories", ["Slider"])
            if str(value).strip()
        )
        return KosgebUpdatesCollector(
            search_url=str(entry.options.get("search_url")),
            query=str(entry.options.get("query", "destek")),
            max_items=int(entry.options.get("max_items", 10)),
            excluded_title_terms=excluded_terms,
            excluded_categories=excluded_categories,
        )
    if entry.definition.source_type == "tubitak_updates_html":
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return TubitakUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 15)),
            included_terms=included_terms,
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "sanayi_incentives_api":
        units = tuple(
            (
                str(value.get("code", "")).strip(),
                str(value.get("id", "")).strip(),
                str(value.get("name", "")).strip(),
            )
            for value in entry.options.get("units", [])
            if isinstance(value, dict)
            and str(value.get("code", "")).strip()
            and str(value.get("id", "")).strip()
            and str(value.get("name", "")).strip()
        )
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return SanayiIncentivesCollector(
            api_url=str(entry.options.get("api_url")),
            root_url=str(entry.options.get("root_url")),
            units=units,
            page_size=int(entry.options.get("page_size", 20)),
            max_items=int(entry.options.get("max_items", 30)),
            included_terms=included_terms,
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "aym_norm_decisions_api":
        queries = tuple(
            str(value)
            for value in entry.options.get("queries", [])
            if str(value).strip()
        )
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        return AymNormDecisionsCollector(
            api_url=str(entry.options.get("api_url")),
            root_url=str(entry.options.get("root_url")),
            queries=queries,
            included_terms=included_terms,
            page_size=int(entry.options.get("page_size", 20)),
            max_items=int(entry.options.get("max_items", 30)),
        )
    if entry.definition.source_type == "danistay_tax_decisions_api":
        queries = tuple(
            str(value)
            for value in entry.options.get("queries", [])
            if str(value).strip()
        )
        return DanistayTaxDecisionsCollector(
            root_url=str(entry.options.get("root_url")),
            queries=queries,
            page_size=int(entry.options.get("page_size", 30)),
            max_items=int(entry.options.get("max_items", 30)),
        )
    if entry.definition.source_type == "development_agency_supports_html":
        return DevelopmentAgencySupportsCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 40)),
        )
    if entry.definition.source_type == "google_news_rss":
        queries = tuple(
            str(value)
            for value in entry.options.get("queries", [])
            if str(value).strip()
        )
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return GoogleNewsSignalsCollector(
            feed_url=str(entry.options.get("feed_url")),
            queries=queries,
            excluded_title_terms=excluded_terms,
            batch_size=int(entry.options.get("batch_size", 6)),
            max_items=int(entry.options.get("max_items", 60)),
        )
    if entry.definition.source_type == "google_news_topic_rss":
        return GoogleNewsBusinessTopicCollector(
            feed_url=str(entry.options.get("feed_url")),
            max_items=int(entry.options.get("max_items", 100)),
        )
    if entry.definition.source_type == "professional_media_feeds":
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return ProfessionalMediaCollector(
            alomaliye_api_url=str(entry.options.get("alomaliye_api_url")),
            muhasebetr_feed_url=str(entry.options.get("muhasebetr_feed_url")),
            included_terms=included_terms,
            excluded_title_terms=excluded_terms,
            items_per_feed=int(entry.options.get("items_per_feed", 30)),
            max_items=int(entry.options.get("max_items", 50)),
        )
    if entry.definition.source_type == "economy_press_rss":
        feeds = tuple(
            (str(value.get("name", "")).strip(), str(value.get("url", "")).strip())
            for value in entry.options.get("feeds", [])
            if isinstance(value, dict)
            and str(value.get("name", "")).strip()
            and str(value.get("url", "")).strip()
        )
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return EconomyPressCollector(
            feeds=feeds,
            included_terms=included_terms,
            excluded_title_terms=excluded_terms,
            max_items=int(entry.options.get("max_items", 40)),
        )
    if entry.definition.source_type == "vdk_digital_updates_html":
        return VdkDigitalUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 15)),
        )
    if entry.definition.source_type == "tbmm_proposals_api":
        included_terms = tuple(
            str(value)
            for value in entry.options.get("included_terms", [])
            if str(value).strip()
        )
        return TbmmProposalsCollector(
            api_url=str(entry.options.get("api_url")),
            scan_limit=int(entry.options.get("scan_limit", 100)),
            max_items=int(entry.options.get("max_items", 30)),
            included_terms=included_terms,
        )
    if entry.definition.source_type == "tuik_press_releases_api":
        return TuikPressReleaseCollector(
            api_url=str(entry.options.get("api_url")),
            max_items=int(entry.options.get("max_items", 50)),
        )
    if entry.definition.source_type == "tbb_statistical_reports_html":
        return TbbStatisticalReportsCollector(
            list_url=str(entry.options.get("list_url")),
            initial_backfill=bool(entry.options.get("_initial_backfill_active", False)),
            backfill_days=int(entry.options.get("backfill_days", 365)),
            regular_pages=int(entry.options.get("regular_pages", 2)),
            backfill_max_pages=int(entry.options.get("backfill_max_pages", 20)),
            old_page_stop=int(entry.options.get("old_page_stop", 2)),
            max_items=int(entry.options.get("max_items", 200)),
            backfill_version=int(entry.options.get("backfill_version", 1)),
            enrich_details=bool(entry.options.get("enrich_details", True)),
        )
    if entry.definition.source_type == "tuik_release_calendar_api":
        return TuikReleaseCalendarCollector(
            api_url_template=str(entry.options.get("api_url_template")),
            horizon_days=int(entry.options.get("horizon_days", 120)),
        )
    if entry.definition.source_type == "sbb_official_rss":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return SbbUpdatesCollector(
            feed_url=str(entry.options.get("feed_url")),
            max_items=int(entry.options.get("max_items", 20)),
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "muhasebat_updates_api":
        return MuhasebatUpdatesCollector(
            api_url=str(entry.options.get("api_url")),
            category=str(entry.options.get("feed_category", "genel")),
            page_size=int(entry.options.get("page_size", 25)),
        )
    if entry.definition.source_type == "hmb_announcements_api":
        categories = tuple(
            str(value) for value in entry.options.get("categories", []) if str(value).strip()
        )
        return HmbAnnouncementsCollector(
            api_url=str(entry.options.get("api_url")),
            categories=categories,
            page_size=int(entry.options.get("page_size", 10)),
        )
    if entry.definition.source_type == "kgk_updates_html":
        return KgkUpdatesCollector(
            feeds=(
                ("Duyurular", str(entry.options.get("announcements_url"))),
                (
                    "Standart ve Düzenleme Güncellemeleri",
                    str(entry.options.get("published_url")),
                ),
            ),
            max_items_per_feed=int(entry.options.get("max_items_per_feed", 15)),
        )
    if entry.definition.source_type == "kvkk_updates_html":
        excluded_terms = tuple(
            str(value)
            for value in entry.options.get("excluded_title_terms", [])
            if str(value).strip()
        )
        return KvkkUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 20)),
            excluded_title_terms=excluded_terms,
        )
    if entry.definition.source_type == "turmob_updates_html":
        return TurmobUpdatesCollector(
            feeds=(
                (
                    "sirkuler",
                    "Mevzuat Sirkülerleri",
                    str(entry.options.get("circulars_url")),
                ),
                (
                    "duyuru",
                    "Haberler ve Duyurular",
                    str(entry.options.get("announcements_url")),
                ),
            ),
            max_items_per_feed=int(entry.options.get("max_items_per_feed", 10)),
        )
    if entry.definition.source_type == "ismmmo_circulars_html":
        return IsmmmoCircularsCollector(
            landing_url=str(entry.options.get("landing_url")),
            max_items=int(entry.options.get("max_items", 20)),
        )
    if entry.definition.source_type == "asmmmo_updates_html":
        return AsmmmoUpdatesCollector(
            list_url=str(entry.options.get("list_url")),
            max_items=int(entry.options.get("max_items", 20)),
        )
    if entry.definition.source_type == "masak_updates_api":
        return MasakUpdatesCollector(
            api_url=str(entry.options.get("api_url")),
            category=str(entry.options.get("feed_category", "duyurular")),
            page_size=int(entry.options.get("page_size", 25)),
        )
    if entry.definition.source_type == "mevzuat_updates_api":
        return MevzuatUpdatesCollector(
            root_url=str(entry.options.get("root_url")),
            api_url=str(entry.options.get("api_url")),
            max_items=int(entry.options.get("max_items", 25)),
        )
    raise ValueError(f"Desteklenmeyen collector türü: {entry.definition.source_type}")


def sync_catalog(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        for entry in load_catalog().values():
            definition = entry.definition
            source = session.scalar(select(Source).where(Source.code == definition.code))
            if source is None:
                source = Source(
                    code=definition.code,
                    name=definition.name,
                    source_type=definition.source_type,
                    enabled=definition.enabled,
                    schedule=definition.schedule,
                )
                session.add(source)
            source.name = definition.name
            source.source_type = definition.source_type
            source.priority = definition.priority
            source.category = definition.category
            source.empty_result_policy = definition.empty_result_policy
            source.alert_after_failures = definition.alert_after_failures
            source.alert_after_empty_runs = definition.alert_after_empty_runs
            if source.schedule and source.schedule.endswith(" * * 1-5"):
                source.schedule = source.schedule.removesuffix("1-5") + "mon-fri"


def load_effective_catalog(
    session_factory: sessionmaker[Session],
) -> dict[str, CatalogEntry]:
    """Merge packaged collector details with user-managed database settings."""
    catalog = load_catalog()
    with session_factory() as session:
        overrides = {
            source.code: source
            for source in session.scalars(select(Source).where(Source.code.in_(catalog)))
        }
    return {
        code: CatalogEntry(
            definition=replace(
                entry.definition,
                enabled=overrides[code].enabled,
                schedule=overrides[code].schedule,
            )
            if code in overrides
            else entry.definition,
            options=entry.options,
        )
        for code, entry in catalog.items()
    }

