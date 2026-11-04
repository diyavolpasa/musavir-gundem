from __future__ import annotations

import ipaddress
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Document, Source
from app.services.event_processing import normalize_event_title
from app.source_catalog import load_catalog

CALENDAR_TYPES = frozenset({"gib_tax_calendar_api", "tuik_release_calendar_api"})


@dataclass(frozen=True, slots=True)
class DataQualityIssue:
    kind: str
    severity: str
    source_name: str
    title: str
    detail: str
    url: str | None = None


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    document_count: int
    source_count: int
    checked_link_count: int
    duplicate_groups: int
    issues: tuple[DataQualityIssue, ...]

    @property
    def error_count(self) -> int:
        return sum(issue.severity == "error" for issue in self.issues)

    @property
    def warning_count(self) -> int:
        return sum(issue.severity == "warning" for issue in self.issues)


def run_data_quality_audit(
    session: Session,
    *,
    check_links: bool = False,
    client: httpx.Client | None = None,
    max_links: int = 30,
    now: datetime | None = None,
) -> DataQualityReport:
    current = _naive_utc(now or datetime.now(UTC))
    rows = list(
        session.execute(
            select(Document, Source)
            .join(Source, Source.id == Document.source_id)
            .order_by(Document.source_id, Document.published_at, Document.id)
        ).all()
    )
    issues: list[DataQualityIssue] = []
    duplicate_candidates: dict[
        tuple[int, str, str, str], list[tuple[Document, Source]]
    ] = (
        defaultdict(list)
    )
    valid_rows: list[tuple[Document, Source]] = []

    for row in rows:
        document, source = row.Document, row.Source
        parsed = urlparse(document.url)
        if not _valid_public_url(parsed):
            issues.append(
                _issue(
                    "Geçersiz bağlantı",
                    "error",
                    source,
                    document,
                    "Bağlantı HTTP/HTTPS biçiminde veya genel bir alan adında değil.",
                )
            )
        else:
            valid_rows.append((document, source))

        published = _naive_utc(document.published_at) if document.published_at else None
        if published is None:
            issues.append(
                _issue(
                    "Eksik tarih",
                    "warning",
                    source,
                    document,
                    "Kayıtta yayın veya rapor dönemi tarihi bulunmuyor.",
                )
            )
        elif source.source_type not in CALENDAR_TYPES:
            tolerance = timedelta(days=90 if source.code == "tbb_istatistik" else 7)
            if published > current + tolerance:
                issues.append(
                    _issue(
                        "Şüpheli tarih",
                        "warning",
                        source,
                        document,
                        "Tarih, izin verilen gelecek toleransının ilerisinde.",
                    )
                )
            elif published < datetime(2000, 1, 1):
                issues.append(
                    _issue(
                        "Şüpheli tarih",
                        "warning",
                        source,
                        document,
                        "Tarih 2000 yılından daha eski.",
                    )
                )

        published_day = published.date().isoformat() if published else "tarihsiz"
        duplicate_context = ""
        if source.source_type in CALENDAR_TYPES:
            metadata = document.item_metadata or {}
            duplicate_context = "|".join(
                str(metadata.get(key) or "")
                for key in ("period", "start_date", "deadline", "tax_type", "subject")
            )
        duplicate_candidates[
            (
                source.id,
                normalize_event_title(document.title),
                published_day,
                normalize_event_title(duplicate_context),
            )
        ].append((document, source))

        if source.code == "tbb_istatistik":
            metadata = document.item_metadata or {}
            if not metadata.get("report_type"):
                issues.append(
                    _issue(
                        "Eksik TBB türü",
                        "warning",
                        source,
                        document,
                        "Rapor türü sınıflandırılmamış.",
                    )
                )
            if not metadata.get("attachments") and not metadata.get("data_links"):
                issues.append(
                    _issue(
                        "Eksik rapor dosyası",
                        "warning",
                        source,
                        document,
                        "PDF/Excel gibi indirilebilir rapor dosyası henüz alınmamış.",
                    )
                )
            period_date = str(metadata.get("period_date") or "")[:10]
            if published and period_date and period_date != published.date().isoformat():
                issues.append(
                    _issue(
                        "Dönem tarihi uyuşmazlığı",
                        "error",
                        source,
                        document,
                        "TBB dönem tarihi ile kayıt tarihi aynı değil.",
                    )
                )

    duplicate_groups = 0
    for candidates in duplicate_candidates.values():
        if len(candidates) < 2:
            continue
        duplicate_groups += 1
        document, source = candidates[0]
        issues.append(
            _issue(
                "Olası mükerrer",
                "warning",
                source,
                document,
                f"Aynı kaynak, başlık ve tarihle {len(candidates)} kayıt bulundu.",
            )
        )

    checked_link_count = 0
    if check_links:
        allowed_hosts = _configured_hosts()
        candidates = _balanced_recent_rows(valid_rows, max_links=max_links)
        owns_client = client is None
        link_client = client or httpx.Client(
            timeout=httpx.Timeout(6.0),
            follow_redirects=True,
            headers={"User-Agent": "MusavirGundem-DataQuality/1.0"},
        )
        try:
            for document, source in candidates:
                host = (urlparse(document.url).hostname or "").lower()
                if not _host_allowed(host, allowed_hosts):
                    continue
                checked_link_count += 1
                try:
                    response = link_client.head(document.url)
                    if response.status_code in {405, 501}:
                        continue
                    if response.status_code in {404, 410} or response.status_code >= 500:
                        issues.append(
                            _issue(
                                "Bozuk bağlantı",
                                "error",
                                source,
                                document,
                                f"Sunucu HTTP {response.status_code} yanıtı verdi.",
                            )
                        )
                except httpx.HTTPError as exc:
                    issues.append(
                        _issue(
                            "Bağlantıya erişilemedi",
                            "warning",
                            source,
                            document,
                            str(exc)[:220],
                        )
                    )
        finally:
            if owns_client:
                link_client.close()

    issues.sort(key=lambda issue: (issue.severity != "error", issue.source_name, issue.title))
    return DataQualityReport(
        document_count=len(rows),
        source_count=len({row.Source.id for row in rows}),
        checked_link_count=checked_link_count,
        duplicate_groups=duplicate_groups,
        issues=tuple(issues[:500]),
    )


def _issue(
    kind: str,
    severity: str,
    source: Source,
    document: Document,
    detail: str,
) -> DataQualityIssue:
    return DataQualityIssue(
        kind=kind,
        severity=severity,
        source_name=source.name,
        title=document.title,
        detail=detail,
        url=document.url,
    )


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _valid_public_url(parsed: object) -> bool:
    scheme = getattr(parsed, "scheme", "")
    hostname = (getattr(parsed, "hostname", "") or "").lower()
    if scheme not in {"http", "https"} or not hostname or hostname == "localhost":
        return False
    try:
        return not ipaddress.ip_address(hostname).is_private
    except ValueError:
        return "." in hostname


def _configured_hosts() -> set[str]:
    hosts: set[str] = set()
    for entry in load_catalog().values():
        for value in _walk_values(entry.options):
            if not isinstance(value, str) or not value.startswith(("http://", "https://")):
                continue
            hostname = (urlparse(value).hostname or "").lower()
            if hostname:
                hosts.add(hostname)
    return hosts


def _walk_values(value: object) -> list[object]:
    if isinstance(value, dict):
        return [item for nested in value.values() for item in _walk_values(nested)]
    if isinstance(value, (list, tuple)):
        return [item for nested in value for item in _walk_values(nested)]
    return [value]


def _host_allowed(host: str, allowed_hosts: set[str]) -> bool:
    return any(host == allowed or host.endswith(f".{allowed}") for allowed in allowed_hosts)


def _balanced_recent_rows(
    rows: list[tuple[Document, Source]], *, max_links: int
) -> list[tuple[Document, Source]]:
    by_source: dict[int, list[tuple[Document, Source]]] = defaultdict(list)
    for row in rows:
        by_source[row[1].id].append(row)
    for values in by_source.values():
        values.sort(key=lambda row: row[0].fetched_at, reverse=True)
    selected: list[tuple[Document, Source]] = []
    while len(selected) < max_links:
        added = False
        for source_id in sorted(by_source):
            if by_source[source_id] and len(selected) < max_links:
                selected.append(by_source[source_id].pop(0))
                added = True
        if not added:
            break
    return selected
