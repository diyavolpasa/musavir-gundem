from __future__ import annotations

import hashlib
import hmac
import logging
import re
from calendar import monthrange
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated
from urllib.parse import parse_qs, quote, urlencode
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.background import BackgroundTask

from app import __version__
from app.collectors.google_news_signals import GOOGLE_NEWS_BUSINESS_TOPIC_URL
from app.db.models import (
    AuthSession,
    DigestDelivery,
    Document,
    Event,
    EventDocument,
    NotificationDelivery,
    NotificationSourcePreference,
    Run,
    SavedFilter,
    SchedulePreset,
    Source,
    SourceAlert,
    TrendObservation,
    TrendRun,
    User,
)
from app.diagnostics import create_diagnostic_bundle
from app.paths import AppPaths
from app.scheduler_service import refresh_source_job
from app.security.auth import (
    SESSION_COOKIE,
    SESSION_LIFETIME,
    UserInputError,
    create_auth_session,
    create_user,
    delete_auth_session,
    hash_password,
    hash_session_token,
    normalize_username,
    utc_now,
    verify_password,
)
from app.security.redaction import redact_text
from app.services.data_quality import run_data_quality_audit
from app.services.document_export import export_csv, export_xlsx
from app.services.economic_indicators import get_economic_indicators
from app.services.event_processing import synchronize_events
from app.services.google_trends import normalize_trend_query, run_google_trends
from app.services.maintenance import (
    create_database_backup,
    data_directories,
    database_path,
    delete_backup,
    get_settings,
    list_backups,
    resolve_backup,
    restore_database_backup,
    run_cleanup,
)
from app.services.manual_scan import ManualScanService
from app.services.notifications import (
    SMTP_PASSWORD_ENV,
    get_notification_settings,
    send_daily_digest,
    send_test_email,
    set_source_notifications,
    smtp_password_configured,
    source_notifications_enabled,
)
from app.services.windows_startup import set_startup_enabled, startup_status
from app.source_catalog import load_catalog, load_effective_catalog

ISTANBUL = ZoneInfo("Europe/Istanbul")
logger = logging.getLogger(__name__)
CALENDAR_SOURCE_TYPES = frozenset(
    {"gib_tax_calendar_api", "tuik_release_calendar_api"}
)
SUPPORTING_SOURCE_CODES = frozenset(
    {"tbb_istatistik", "tuik_bulten", "tcmb_kur", "tcmb_faiz"}
)
MAIN_FEED_EXCLUDED_SOURCE_CODES = SUPPORTING_SOURCE_CODES | {"gnews_is"}
EVENT_WORKFLOW_STATUSES = frozenset({"new", "seen", "important", "skipped"})
TURKISH_MONTHS = (
    "",
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
)
_DUMMY_PASSWORD_HASH = hash_password("not-a-real-password")


class _LoginRateLimiter:
    def __init__(self, *, limit: int = 5, window_seconds: int = 15 * 60) -> None:
        self._limit = limit
        self._window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            attempts = self._attempts[key]
            self._discard_expired(attempts)
            return len(attempts) >= self._limit

    def record_failure(self, key: str) -> None:
        with self._lock:
            attempts = self._attempts[key]
            self._discard_expired(attempts)
            attempts.append(monotonic())

    def clear(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)

    def _discard_expired(self, attempts: deque[float]) -> None:
        cutoff = monotonic() - self._window_seconds
        while attempts and attempts[0] < cutoff:
            attempts.popleft()


def _safe_next_path(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


async def _urlencoded_form(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return {}
    body = await request.body()
    if len(body) > 16_384:
        raise HTTPException(status_code=413, detail="Form verisi çok büyük")
    values = parse_qs(body.decode("utf-8", errors="strict"), keep_blank_values=True)
    return {key: items[-1] for key, items in values.items() if items}


def _request_identity(request: Request, username: str) -> str:
    address = request.headers.get("cf-connecting-ip")
    if not address:
        address = request.client.host if request.client else "unknown"
    value = f"{normalize_username(username)}|{address}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _apply_security_headers(response: Response, request: Request) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'"
    )
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    forwarded_proto = request.headers.get("x-forwarded-proto", "").lower()
    if request.url.scheme == "https" or forwarded_proto == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


def format_tr_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(ISTANBUL).strftime("%d.%m.%Y %H:%M")


def status_label(value: str) -> str:
    return {
        "healthy": "Sağlıklı",
        "warning": "İzleniyor",
        "error": "Hatalı",
        "unknown": "Henüz çalışmadı",
        "success": "Başarılı",
        "running": "Çalışıyor",
        "new": "Yeni",
        "seen": "Görüldü",
        "important": "Önemli",
        "skipped": "Atlandı",
        "open": "Açık",
        "resolved": "Çözüldü",
    }.get(value, value)


def schedule_label(value: str | None) -> str:
    if not value:
        return "Yalnızca manuel"
    parts = value.split()
    if len(parts) != 5 or parts[2:4] != ["*", "*"]:
        return value
    minute, hour, _, _, weekday = parts
    day_labels = {
        "*": "Her gün",
        "1-5": "İş günleri",
        "mon-fri": "İş günleri",
        "mon": "Pazartesi",
        "tue": "Salı",
        "wed": "Çarşamba",
        "thu": "Perşembe",
        "fri": "Cuma",
        "sat": "Cumartesi",
        "sun": "Pazar",
    }
    if weekday in day_labels:
        day_label = day_labels[weekday]
    else:
        weekday_parts = weekday.split(",")
        if not weekday_parts or not all(part in day_labels for part in weekday_parts):
            return value
        day_label = ", ".join(day_labels[part] for part in weekday_parts)
    if "-" in hour and "/" in hour:
        span, step = hour.split("/", 1)
        first, last = span.split("-", 1)
        first_time = f"{int(first):02d}:{int(minute):02d}"
        last_time = f"{int(last):02d}:{int(minute):02d}"
        frequency = f"{step} saatte bir · {first_time}–{last_time}"
        return frequency if weekday == "*" else f"{day_label} · {frequency}"
    if "," in hour:
        times = [f"{int(item):02d}:{int(minute):02d}" for item in hour.split(",")]
        joined = ", ".join(times[:-1]) + f" ve {times[-1]}"
        frequency = day_label if weekday != "*" else f"Günde {len(times)} kez"
        return f"{frequency} · {joined}"
    return f"{day_label} · {int(hour):02d}:{int(minute):02d}"


def trend_volume_label(value: int) -> str:
    if value >= 1_000_000:
        number = value / 1_000_000
        return f"{number:g}M+"
    if value >= 1_000:
        number = value / 1_000
        return f"{number:g}K+"
    return f"{value}+"


def trend_growth_label(value: int) -> str:
    return f"%{value:,}".replace(",", ".")


def format_file_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{value} B"


def _build_custom_schedule(minute_value: str, hours_value: str, days_value: str) -> str:
    try:
        minute = int(minute_value)
    except ValueError as exc:
        raise ValueError("Dakika 0-59 arasında olmalı") from exc
    if not 0 <= minute <= 59:
        raise ValueError("Dakika 0-59 arasında olmalı")
    hours = re.sub(r"\s+", "", hours_value)
    if not hours or not re.fullmatch(r"[0-9,*/-]+", hours):
        raise ValueError("Saat düzeni geçersiz")
    day_map = {
        "every_day": "*",
        "weekdays": "mon-fri",
        "monday": "mon",
        "tuesday": "tue",
        "wednesday": "wed",
        "thursday": "thu",
        "friday": "fri",
        "saturday": "sat",
        "sunday": "sun",
    }
    if days_value in day_map:
        days = day_map[days_value]
    else:
        selected_days = days_value.split(",") if days_value else []
        allowed_days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        if not selected_days or not all(day in allowed_days for day in selected_days):
            raise ValueError("En az bir geçerli gün seçin")
        selected_days = list(dict.fromkeys(selected_days))
        if selected_days == list(allowed_days):
            days = "*"
        elif selected_days == list(allowed_days[:5]):
            days = "mon-fri"
        else:
            days = ",".join(selected_days)
    expression = f"{minute} {hours} * * {days}"
    try:
        CronTrigger.from_crontab(expression, timezone=ISTANBUL)
    except ValueError as exc:
        raise ValueError("Saat düzeni geçersiz") from exc
    return expression


def _utc_boundary(day: date, *, end: bool = False) -> datetime:
    boundary_day = day + timedelta(days=1) if end else day
    local_value = datetime.combine(boundary_day, time.min, tzinfo=ISTANBUL)
    return local_value.astimezone(UTC).replace(tzinfo=None)


def _parse_filter_date(value: str | None, label: str) -> tuple[date | None, str | None]:
    if not value:
        return None, None
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, f"{label} için geçerli bir tarih seçin."


def create_app(
    session_factory: sessionmaker[Session],
    *,
    scheduler: BackgroundScheduler | None = None,
    manual_scan_service: ManualScanService | None = None,
    auth_enabled: bool = True,
) -> FastAPI:
    synchronize_events(session_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if scheduler is not None and not scheduler.running:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None and scheduler.running:
                scheduler.shutdown(wait=False)

    base_dir = Path(__file__).resolve().parent
    templates = Jinja2Templates(directory=base_dir / "templates")
    templates.env.filters["tr_datetime"] = format_tr_datetime
    templates.env.filters["status_label"] = status_label
    templates.env.filters["schedule_label"] = schedule_label
    templates.env.filters["trend_volume"] = trend_volume_label
    templates.env.filters["trend_growth"] = trend_growth_label
    templates.env.filters["file_size"] = format_file_size
    logo_map = {
        code: Path(str(entry.options.get("logo", "source-generic.svg"))).name
        for code, entry in load_catalog().items()
    }
    templates.env.globals["source_logo"] = lambda code: (
        f"/static/logos/{logo_map.get(code, 'source-generic.svg')}"
    )

    app = FastAPI(
        title="Müşavir Gündem",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.mount("/static", StaticFiles(directory=base_dir / "static"), name="static")
    manual_scan = manual_scan_service or ManualScanService(session_factory)
    login_limiter = _LoginRateLimiter()

    @app.middleware("http")
    async def authenticate_request(request: Request, call_next: object) -> Response:
        request.state.user = None
        request.state.auth_session = None
        if not auth_enabled:
            response = await call_next(request)  # type: ignore[operator]
            return _apply_security_headers(response, request)

        path = request.url.path
        public_path = (
            path.startswith("/static/")
            or path in {"/login", "/setup", "/setup-required", "/healthz"}
        )
        with session_factory() as session:
            has_users = session.scalar(select(User.id).limit(1)) is not None
            if has_users:
                raw_token = request.cookies.get(SESSION_COOKIE)
                if raw_token:
                    row = session.execute(
                        select(AuthSession, User)
                        .join(User, User.id == AuthSession.user_id)
                        .where(
                            AuthSession.token_hash == hash_session_token(raw_token),
                            AuthSession.expires_at > utc_now(),
                            User.active.is_(True),
                        )
                    ).first()
                    if row is not None:
                        request.state.auth_session, request.state.user = row

        if not has_users and not public_path:
            response = RedirectResponse("/setup-required", status_code=303)
            return _apply_security_headers(response, request)
        if has_users and request.state.user is None and not public_path:
            if path.startswith("/api/"):
                response = JSONResponse({"detail": "Oturum açmanız gerekiyor"}, status_code=401)
            else:
                target = path
                if request.url.query:
                    target += f"?{request.url.query}"
                response = RedirectResponse(
                    f"/login?next={quote(target, safe='')}",
                    status_code=303,
                )
            response.delete_cookie(SESSION_COOKIE, path="/")
            return _apply_security_headers(response, request)

        response = await call_next(request)  # type: ignore[operator]
        return _apply_security_headers(response, request)

    def common_context(request: Request, active_page: str) -> dict[str, object]:
        user = request.state.user
        auth_session = request.state.auth_session
        with session_factory.begin() as session:
            notification_settings = get_notification_settings(session)
            global_alerts = []
            if notification_settings.in_app_enabled:
                global_alerts = [
                    (alert, source)
                    for alert, source in session.execute(
                        select(SourceAlert, Source)
                        .join(Source, Source.id == SourceAlert.source_id)
                        .where(SourceAlert.status == "open")
                        .order_by(desc(SourceAlert.last_seen_at))
                    ).all()
                    if source_notifications_enabled(session, source.id)
                ]
        return {
            "version": __version__,
            "active_page": active_page,
            "current_user": user,
            "can_manage": not auth_enabled or (user is not None and user.role == "admin"),
            "csrf_token": auth_session.csrf_token if auth_session is not None else "",
            "global_alerts": global_alerts,
        }

    def login_context(
        request: Request,
        *,
        error: str | None = None,
        next_path: str = "/",
    ) -> dict[str, object]:
        return {
            "request": request,
            "version": __version__,
            "error": error,
            "next_path": next_path,
        }

    def require_admin(request: Request) -> None:
        if not auth_enabled:
            return
        user = request.state.user
        if user is None or user.role != "admin":
            raise HTTPException(status_code=403, detail="Bu işlem yönetici yetkisi gerektirir")

    def require_csrf(request: Request, submitted_token: str | None) -> None:
        if not auth_enabled:
            return
        auth_session = request.state.auth_session
        if auth_session is None or not submitted_token or not hmac.compare_digest(
            submitted_token,
            auth_session.csrf_token,
        ):
            raise HTTPException(status_code=403, detail="Geçersiz işlem doğrulama kodu")

    def require_user(request: Request) -> User:
        user = request.state.user
        if not auth_enabled or user is None:
            raise HTTPException(status_code=401, detail="Oturum açmanız gerekiyor")
        return user

    def saved_filter_url(saved_filter: SavedFilter) -> str:
        path = "/" if saved_filter.page_scope == "today" else "/items"
        parameters: list[tuple[str, str]] = [("saved_filter", str(saved_filter.id))]
        if saved_filter.page_scope == "items":
            if saved_filter.date_from:
                parameters.append(("date_from", saved_filter.date_from))
            if saved_filter.date_to:
                parameters.append(("date_to", saved_filter.date_to))
        for source_code in saved_filter.source_codes or []:
            parameters.append(("source", source_code))
        if saved_filter.hide_calendars:
            parameters.append(("hide_calendars", "true"))
        if saved_filter.event_status != "all":
            parameters.append(("event_status", saved_filter.event_status))
        return f"{path}?{urlencode(parameters)}"

    def user_saved_filters(
        session: Session,
        request: Request,
        page_scope: str,
    ) -> list[SavedFilter]:
        user = request.state.user
        if not auth_enabled or user is None:
            return []
        return list(
            session.scalars(
                select(SavedFilter)
                .where(
                    SavedFilter.user_id == user.id,
                    SavedFilter.page_scope == page_scope,
                )
                .order_by(desc(SavedFilter.is_default), SavedFilter.name)
            ).all()
        )

    def default_filter_redirect(
        session: Session,
        request: Request,
        page_scope: str,
    ) -> RedirectResponse | None:
        user = request.state.user
        if not auth_enabled or user is None or request.url.query:
            return None
        saved_filter = session.scalar(
            select(SavedFilter).where(
                SavedFilter.user_id == user.id,
                SavedFilter.page_scope == page_scope,
                SavedFilter.is_default.is_(True),
            )
        )
        if saved_filter is None:
            return None
        return RedirectResponse(saved_filter_url(saved_filter), status_code=303)

    @app.get("/setup-required", response_class=HTMLResponse)
    def setup_required(request: Request) -> Response:
        if not auth_enabled:
            return RedirectResponse("/", status_code=303)
        with session_factory() as session:
            if session.scalar(select(User.id).limit(1)) is not None:
                return RedirectResponse("/login", status_code=303)
        return RedirectResponse("/setup", status_code=303)

    def setup_context(request: Request, *, error: str | None = None) -> dict[str, object]:
        return {"request": request, "version": __version__, "error": error}

    def require_local_setup_request(request: Request) -> None:
        if request.headers.get("cf-connecting-ip"):
            raise HTTPException(
                status_code=403,
                detail="İlk yönetici hesabı yalnızca yerel bilgisayardan oluşturulabilir",
            )
        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
            raise HTTPException(
                status_code=403,
                detail="İlk yönetici hesabı yalnızca yerel bilgisayardan oluşturulabilir",
            )

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request) -> Response:
        if not auth_enabled:
            return RedirectResponse("/", status_code=303)
        require_local_setup_request(request)
        with session_factory() as session:
            if session.scalar(select(User.id).limit(1)) is not None:
                return RedirectResponse("/login", status_code=303)
        return templates.TemplateResponse(
            request=request,
            name="setup.html",
            context=setup_context(request),
        )

    @app.post("/setup", response_class=HTMLResponse)
    async def setup_first_admin(request: Request) -> Response:
        if not auth_enabled:
            return RedirectResponse("/", status_code=303)
        require_local_setup_request(request)
        form = await _urlencoded_form(request)
        username = form.get("username", "").strip()
        display_name = form.get("display_name", "").strip() or username
        password = form.get("password", "")
        confirmation = form.get("password_confirmation", "")
        if password != confirmation:
            return templates.TemplateResponse(
                request=request,
                name="setup.html",
                context=setup_context(request, error="Şifreler eşleşmiyor."),
                status_code=400,
            )
        with session_factory() as session:
            if session.scalar(select(User.id).limit(1)) is not None:
                return RedirectResponse("/login", status_code=303)
        try:
            create_user(
                session_factory,
                username=username,
                password=password,
                role="admin",
                display_name=display_name,
            )
        except UserInputError as exc:
            return templates.TemplateResponse(
                request=request,
                name="setup.html",
                context=setup_context(request, error=str(exc)),
                status_code=400,
            )
        logger.info("İlk yönetici hesabı yerel kurulum ekranından oluşturuldu")
        return RedirectResponse("/login?created=1", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(
        request: Request,
        next: str | None = None,
    ) -> Response:
        if not auth_enabled or request.state.user is not None:
            return RedirectResponse("/", status_code=303)
        with session_factory() as session:
            if session.scalar(select(User.id).limit(1)) is None:
                return RedirectResponse("/setup-required", status_code=303)
        next_path = _safe_next_path(next)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context=login_context(request, next_path=next_path),
        )

    @app.post("/login", response_class=HTMLResponse)
    async def login(request: Request) -> Response:
        if not auth_enabled:
            return RedirectResponse("/", status_code=303)
        form = await _urlencoded_form(request)
        username = form.get("username", "")
        password = form.get("password", "")
        next_path = _safe_next_path(form.get("next"))
        rate_key = _request_identity(request, username)
        if login_limiter.is_blocked(rate_key):
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context=login_context(
                    request,
                    error="Çok fazla başarısız deneme yapıldı. 15 dakika sonra tekrar deneyin.",
                    next_path=next_path,
                ),
                status_code=429,
            )

        with session_factory() as session:
            user = session.scalar(
                select(User).where(
                    User.username_normalized == normalize_username(username),
                    User.active.is_(True),
                )
            )
        encoded = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
        if not verify_password(password, encoded) or user is None:
            login_limiter.record_failure(rate_key)
            logger.warning("Başarısız giriş denemesi; kimlik=%s", rate_key[:12])
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context=login_context(
                    request,
                    error="Kullanıcı adı veya şifre hatalı.",
                    next_path=next_path,
                ),
                status_code=401,
            )

        login_limiter.clear(rate_key)
        raw_token, _auth_session = create_auth_session(session_factory, user_id=user.id)
        response = RedirectResponse(next_path, status_code=303)
        forwarded_proto = request.headers.get("x-forwarded-proto", "").lower()
        response.set_cookie(
            SESSION_COOKIE,
            raw_token,
            max_age=int(SESSION_LIFETIME.total_seconds()),
            httponly=True,
            secure=request.url.scheme == "https" or forwarded_proto == "https",
            samesite="lax",
            path="/",
        )
        logger.info("Oturum açıldı; user_id=%s role=%s", user.id, user.role)
        return response

    @app.post("/logout", response_class=RedirectResponse)
    async def logout(request: Request) -> RedirectResponse:
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        delete_auth_session(session_factory, request.cookies.get(SESSION_COOKIE))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    def document_rows(
        session: Session,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        source_codes: Sequence[str] = (),
        hide_calendars: bool = False,
        limit: int = 250,
        descending: bool = True,
    ) -> list[object]:
        order = desc(Document.published_at) if descending else Document.published_at
        statement = (
            select(Document, Source)
            .join(Source, Source.id == Document.source_id)
            .where(Source.enabled.is_(True))
            .where(Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES))
            .order_by(order, desc(Document.id))
            .limit(limit)
        )
        if date_from is not None:
            statement = statement.where(Document.published_at >= _utc_boundary(date_from))
        if date_to is not None:
            statement = statement.where(Document.published_at < _utc_boundary(date_to, end=True))
        if source_codes:
            statement = statement.where(Source.code.in_(source_codes))
        if hide_calendars:
            statement = statement.where(Source.source_type.not_in(CALENDAR_SOURCE_TYPES))
        return list(session.execute(statement).all())

    def event_cards(
        session: Session,
        rows: Sequence[object],
        *,
        event_status: str = "all",
    ) -> list[dict[str, object]]:
        selected: dict[int, tuple[Document, Source]] = {
            row.Document.id: (row.Document, row.Source) for row in rows
        }
        if not selected:
            return []
        links = session.execute(
            select(EventDocument, Event)
            .join(Event, Event.id == EventDocument.event_id)
            .where(EventDocument.document_id.in_(selected))
        ).all()
        grouped: dict[int, dict[str, object]] = {}
        for link, event in links:
            document, source = selected[link.document_id]
            card = grouped.setdefault(
                event.id,
                {
                    "event": event,
                    "entries": [],
                    "source_codes": set(),
                },
            )
            card["entries"].append((document, source))  # type: ignore[union-attr]
            card["source_codes"].add(source.code)  # type: ignore[union-attr]

        evidence_rows = session.execute(
            select(EventDocument.event_id, Document, Source)
            .join(Document, Document.id == EventDocument.document_id)
            .join(Source, Source.id == Document.source_id)
            .where(EventDocument.event_id.in_(grouped))
        ).all()
        evidence_by_event: dict[int, list[tuple[Document, Source]]] = defaultdict(list)
        for event_id, document, source in evidence_rows:
            evidence_by_event[event_id].append((document, source))

        cards: list[dict[str, object]] = []
        for card in grouped.values():
            event = card["event"]
            assert isinstance(event, Event)
            if event_status != "all" and event.status != event_status:
                continue
            entries = evidence_by_event[event.id]
            entries.sort(
                key=lambda entry: (
                    {"P1": 3, "P2": 2, "P3": 1}.get(entry[1].priority, 0),
                    entry[0].published_at or entry[0].fetched_at,
                ),
                reverse=True,
            )
            primary_entry = next(
                (
                    entry
                    for entry in entries
                    if entry[0].id == event.primary_document_id
                ),
                entries[0],
            )
            document, source = primary_entry
            cards.append(
                {
                    **card,
                    "entries": entries,
                    "document": document,
                    "source": source,
                    "visible_source_count": len(card["source_codes"]),
                }
            )
        cards.sort(
            key=lambda card: (
                card["event"].score,
                card["event"].published_at or datetime.min,
            ),
            reverse=True,
        )
        return cards

    def export_document_rows(
        session: Session,
        *,
        scope: str,
        query: str,
        date_from: date | None,
        date_to: date | None,
        source_codes: Sequence[str],
        hide_calendars: bool,
        event_status: str,
    ) -> list[tuple[Document, Source]]:
        if scope == "items":
            rows = document_rows(
                session,
                date_from=date_from,
                date_to=date_to or datetime.now(ISTANBUL).date(),
                source_codes=source_codes,
                hide_calendars=hide_calendars,
                limit=10_000,
            )
        else:
            statement = (
                select(Document, Source)
                .join(Source, Source.id == Document.source_id)
                .where(
                    Source.source_type != "demo",
                    Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES),
                )
                .order_by(desc(Document.published_at), desc(Document.id))
                .limit(10_000)
            )
            if date_from is not None:
                statement = statement.where(
                    Document.published_at >= _utc_boundary(date_from)
                )
            if date_to is not None:
                statement = statement.where(
                    Document.published_at < _utc_boundary(date_to, end=True)
                )
            if source_codes:
                statement = statement.where(Source.code.in_(source_codes))
            rows = list(session.execute(statement).all())
        if event_status != "all":
            document_ids = [row.Document.id for row in rows]
            matching_document_ids = set(
                session.scalars(
                    select(EventDocument.document_id)
                    .join(Event, Event.id == EventDocument.event_id)
                    .where(
                        EventDocument.document_id.in_(document_ids),
                        Event.status == event_status,
                    )
                ).all()
            ) if document_ids else set()
            rows = [row for row in rows if row.Document.id in matching_document_ids]
        if query:
            needle = normalize_trend_query(query)
            rows = [
                row
                for row in rows
                if needle
                in normalize_trend_query(
                    f"{row.Document.title} {row.Document.summary_one_line or ''}"
                )
            ]
        return [(row.Document, row.Source) for row in rows]

    @app.get("/", response_class=HTMLResponse)
    def today_page(
        request: Request,
        source: Annotated[list[str] | None, Query()] = None,
        hide_calendars: bool = False,
        event_status: str = "all",
        saved_filter: int | None = None,
    ) -> Response:
        today = datetime.now(ISTANBUL).date()
        selected_event_status = (
            event_status if event_status in EVENT_WORKFLOW_STATUSES else "all"
        )
        selected_sources = tuple(dict.fromkeys(source or []))
        with session_factory() as session:
            redirect = default_filter_redirect(session, request, "today")
            if redirect is not None:
                return redirect
            sources = session.scalars(
                select(Source)
                .where(
                    Source.enabled.is_(True),
                    Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES),
                )
                .order_by(Source.priority, Source.name)
            ).all()
            documents = document_rows(
                session,
                date_from=today,
                date_to=today,
                source_codes=selected_sources,
                hide_calendars=hide_calendars,
            )
            events = event_cards(
                session,
                documents,
                event_status=selected_event_status,
            )
            notification_settings = get_notification_settings(session)
            alerts = []
            if notification_settings.in_app_enabled:
                alerts = [
                    alert
                    for alert in session.scalars(
                        select(SourceAlert)
                        .where(SourceAlert.status == "open")
                        .order_by(desc(SourceAlert.last_seen_at))
                    ).all()
                    if source_notifications_enabled(session, alert.source_id)
                ]
            saved_filters = user_saved_filters(session, request, "today")
        context = common_context(request, "today")
        context.update(
            {
                "request": request,
                "today": today,
                "sources": sources,
                "documents": documents,
                "event_cards": events,
                "alerts": alerts,
                "selected_sources": selected_sources,
                "hide_calendars": hide_calendars,
                "selected_event_status": selected_event_status,
                "saved_filters": saved_filters,
                "selected_saved_filter": saved_filter,
                "filter_page_scope": "today",
                "filter_form_id": "today-filter",
            }
        )
        return templates.TemplateResponse(request=request, name="today.html", context=context)

    @app.get("/items", response_class=HTMLResponse)
    def items_page(
        request: Request,
        date_from: str | None = None,
        date_to: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
        hide_calendars: bool = False,
        event_status: str = "all",
        saved_filter: int | None = None,
    ) -> Response:
        parsed_date_from, date_from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_date_to, date_to_error = _parse_filter_date(date_to, "Bitiş")
        filter_error = date_from_error or date_to_error
        if (
            not filter_error
            and parsed_date_from
            and parsed_date_to
            and parsed_date_from > parsed_date_to
        ):
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."
        today = datetime.now(ISTANBUL).date()
        selected_event_status = (
            event_status if event_status in EVENT_WORKFLOW_STATUSES else "all"
        )
        selected_sources = tuple(dict.fromkeys(source or []))
        with session_factory() as session:
            redirect = default_filter_redirect(session, request, "items")
            if redirect is not None:
                return redirect
            sources = session.scalars(
                select(Source)
                .where(
                    Source.enabled.is_(True),
                    Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES),
                )
                .order_by(Source.priority, Source.name)
            ).all()
            documents = (
                []
                if filter_error
                else document_rows(
                    session,
                    date_from=parsed_date_from,
                    date_to=parsed_date_to or today,
                    source_codes=selected_sources,
                    hide_calendars=hide_calendars,
                )
            )
            events = event_cards(
                session,
                documents,
                event_status=selected_event_status,
            )
            saved_filters = user_saved_filters(session, request, "items")
        context = common_context(request, "items")
        context.update(
            {
                "request": request,
                "sources": sources,
                "documents": documents,
                "event_cards": events,
                "date_from": parsed_date_from,
                "date_to": parsed_date_to,
                "selected_sources": selected_sources,
                "hide_calendars": hide_calendars,
                "selected_event_status": selected_event_status,
                "filter_error": filter_error,
                "today": today,
                "week_ago": today - timedelta(days=6),
                "month_ago": today - timedelta(days=29),
                "saved_filters": saved_filters,
                "selected_saved_filter": saved_filter,
                "filter_page_scope": "items",
                "filter_form_id": "archive-filter",
            }
        )
        return templates.TemplateResponse(request=request, name="items.html", context=context)

    @app.get("/search", response_class=HTMLResponse)
    def search_page(
        request: Request,
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
    ) -> Response:
        query = (q or "").strip()[:160]
        parsed_date_from, date_from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_date_to, date_to_error = _parse_filter_date(date_to, "Bitiş")
        filter_error = date_from_error or date_to_error
        if (
            not filter_error
            and parsed_date_from
            and parsed_date_to
            and parsed_date_from > parsed_date_to
        ):
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."
        selected_sources = tuple(dict.fromkeys(source or []))
        results: list[object] = []
        total_matches = 0
        with session_factory() as session:
            sources = session.scalars(
                select(Source)
                .where(
                    Source.source_type != "demo",
                    Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES),
                )
                .order_by(desc(Source.enabled), Source.name)
            ).all()
            if query and not filter_error:
                statement = (
                    select(Document, Source)
                    .join(Source, Source.id == Document.source_id)
                    .where(
                        Source.source_type != "demo",
                        Source.code.not_in(MAIN_FEED_EXCLUDED_SOURCE_CODES),
                    )
                    .order_by(desc(Document.published_at), desc(Document.id))
                )
                if parsed_date_from is not None:
                    statement = statement.where(
                        Document.published_at >= _utc_boundary(parsed_date_from)
                    )
                if parsed_date_to is not None:
                    statement = statement.where(
                        Document.published_at < _utc_boundary(parsed_date_to, end=True)
                    )
                if selected_sources:
                    statement = statement.where(Source.code.in_(selected_sources))
                needle = normalize_trend_query(query)
                matches = [
                    row
                    for row in session.execute(statement).all()
                    if needle
                    in normalize_trend_query(
                        f"{row.Document.title} {row.Document.summary_one_line or ''}"
                    )
                ]
                total_matches = len(matches)
                results = matches[:250]
        context = common_context(request, "search")
        context.update(
            {
                "request": request,
                "query": query,
                "sources": sources,
                "selected_sources": selected_sources,
                "documents": results,
                "total_matches": total_matches,
                "date_from": parsed_date_from,
                "date_to": parsed_date_to,
                "filter_error": filter_error,
            }
        )
        return templates.TemplateResponse(request=request, name="search.html", context=context)

    def build_document_export(
        request: Request,
        file_type: str,
        scope: str = "items",
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        source: Sequence[str] = (),
        hide_calendars: bool = False,
        event_status: str = "all",
    ) -> Response:
        if scope not in {"items", "search"}:
            raise HTTPException(status_code=400, detail="Geçersiz dışa aktarma kapsamı")
        query = (q or "").strip()[:160]
        if scope == "search" and not query:
            raise HTTPException(status_code=400, detail="Arama dışa aktarımı için kelime gerekli")
        parsed_from, from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_to, to_error = _parse_filter_date(date_to, "Bitiş")
        if from_error or to_error:
            raise HTTPException(status_code=400, detail=from_error or to_error)
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise HTTPException(
                status_code=400,
                detail="Başlangıç tarihi bitiş tarihinden sonra olamaz",
            )
        selected_sources = tuple(dict.fromkeys(source))
        selected_event_status = (
            event_status if event_status in EVENT_WORKFLOW_STATUSES else "all"
        )
        with session_factory() as session:
            valid_codes = set(session.scalars(select(Source.code)).all())
            if not set(selected_sources).issubset(valid_codes):
                raise HTTPException(status_code=400, detail="Geçersiz kaynak seçimi")
            rows = export_document_rows(
                session,
                scope=scope,
                query=query,
                date_from=parsed_from,
                date_to=parsed_to,
                source_codes=selected_sources,
                hide_calendars=hide_calendars,
                event_status=selected_event_status,
            )
        stamp = datetime.now(ISTANBUL).strftime("%Y%m%d-%H%M")
        filename = f"musavir-gundem-{stamp}.{file_type}"
        if file_type == "csv":
            payload = export_csv(rows)
            media_type = "text/csv; charset=utf-8"
        else:
            payload = export_xlsx(rows)
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/exports/documents.csv")
    def export_documents_csv(
        request: Request,
        scope: str = "items",
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
        hide_calendars: bool = False,
        event_status: str = "all",
    ) -> Response:
        return build_document_export(
            request,
            "csv",
            scope,
            q,
            date_from,
            date_to,
            source or (),
            hide_calendars,
            event_status,
        )

    @app.get("/exports/documents.xlsx")
    def export_documents_xlsx(
        request: Request,
        scope: str = "items",
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        source: Annotated[list[str] | None, Query()] = None,
        hide_calendars: bool = False,
        event_status: str = "all",
    ) -> Response:
        return build_document_export(
            request,
            "xlsx",
            scope,
            q,
            date_from,
            date_to,
            source or (),
            hide_calendars,
            event_status,
        )

    @app.get("/trends", response_class=HTMLResponse)
    def trends_page(
        request: Request,
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        collected: str | None = None,
    ) -> Response:
        query = (q or "").strip()[:120]
        parsed_date_from, date_from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_date_to, date_to_error = _parse_filter_date(date_to, "Bitiş")
        filter_error = date_from_error or date_to_error
        if (
            not filter_error
            and parsed_date_from
            and parsed_date_to
            and parsed_date_from > parsed_date_to
        ):
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."

        with session_factory() as session:
            latest_run = session.scalar(
                select(TrendRun).order_by(desc(TrendRun.captured_at)).limit(1)
            )
            latest_success = session.scalar(
                select(TrendRun)
                .join(TrendObservation, TrendObservation.run_id == TrendRun.id)
                .where(TrendRun.status == "success")
                .order_by(desc(TrendObservation.id))
                .limit(1)
            )
            stored_count = session.scalar(select(func.count(TrendObservation.id))) or 0
            rows: list[TrendObservation] = []
            if not filter_error and latest_success is not None:
                statement = select(TrendObservation)
                historical_view = bool(query or parsed_date_from or parsed_date_to)
                if not historical_view:
                    statement = statement.where(TrendObservation.run_id == latest_success.id)
                if parsed_date_from is not None:
                    statement = statement.where(
                        TrendObservation.captured_at >= _utc_boundary(parsed_date_from)
                    )
                if parsed_date_to is not None:
                    statement = statement.where(
                        TrendObservation.captured_at < _utc_boundary(parsed_date_to, end=True)
                    )
                candidates = list(
                    session.scalars(
                        statement.order_by(
                            desc(TrendObservation.captured_at),
                            desc(TrendObservation.started_at),
                            desc(TrendObservation.id),
                        )
                    ).all()
                )
                if query:
                    needle = normalize_trend_query(query)
                    rows = [
                        row
                        for row in candidates
                        if needle in row.query_normalized
                        or any(
                            needle in normalize_trend_query(related)
                            for related in (row.related_queries or [])
                        )
                    ]
                else:
                    rows = candidates

        capture_days = {
            row.captured_at.replace(tzinfo=UTC).astimezone(ISTANBUL).date() for row in rows
        }
        peak_volume = max((row.search_volume for row in rows), default=0)
        today = datetime.now(ISTANBUL).date()
        context = common_context(request, "trends")
        context.update(
            {
                "request": request,
                "rows": rows,
                "query": query,
                "date_from": parsed_date_from,
                "date_to": parsed_date_to,
                "filter_error": filter_error,
                "latest_run": latest_run,
                "latest_success": latest_success,
                "stored_count": stored_count,
                "capture_day_count": len(capture_days),
                "peak_volume": peak_volume,
                "today": today,
                "week_ago": today - timedelta(days=6),
                "month_ago": today - timedelta(days=29),
                "collection_notice": collected,
            }
        )
        return templates.TemplateResponse(request=request, name="trends.html", context=context)

    @app.get("/business-news", response_class=HTMLResponse)
    def business_news_page(
        request: Request,
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        publisher: str | None = None,
        scan: str | None = None,
    ) -> Response:
        query = (q or "").strip()[:160]
        selected_publisher = (publisher or "").strip()[:160]
        parsed_from, from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_to, to_error = _parse_filter_date(date_to, "Bitiş")
        filter_error = from_error or to_error
        if not filter_error and parsed_from and parsed_to and parsed_from > parsed_to:
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."

        rows: list[tuple[Document, Source]] = []
        publishers: set[str] = set()
        stored_count = 0
        total_matches = 0
        source_state: Source | None = None
        with session_factory() as session:
            source_state = session.scalar(select(Source).where(Source.code == "gnews_is"))
            if source_state is not None:
                stored_count = session.scalar(
                    select(func.count(Document.id)).where(
                        Document.source_id == source_state.id
                    )
                ) or 0
                statement = (
                    select(Document, Source)
                    .join(Source, Source.id == Document.source_id)
                    .where(Source.code == "gnews_is")
                    .order_by(desc(Document.published_at), desc(Document.id))
                )
                if parsed_from is not None:
                    statement = statement.where(
                        Document.published_at >= _utc_boundary(parsed_from)
                    )
                if parsed_to is not None:
                    statement = statement.where(
                        Document.published_at < _utc_boundary(parsed_to, end=True)
                    )
                candidates = list(session.execute(statement).all()) if not filter_error else []
                needle = normalize_trend_query(query) if query else ""
                for document, source in candidates:
                    metadata = document.item_metadata or {}
                    item_publisher = str(metadata.get("publisher", "")).strip()
                    if item_publisher:
                        publishers.add(item_publisher)
                    if selected_publisher and item_publisher != selected_publisher:
                        continue
                    if needle and needle not in normalize_trend_query(
                        f"{document.title} {item_publisher}"
                    ):
                        continue
                    total_matches += 1
                    if len(rows) < 250:
                        rows.append((document, source))

        today = datetime.now(ISTANBUL).date()
        context = common_context(request, "business_news")
        context.update(
            {
                "request": request,
                "rows": rows,
                "query": query,
                "date_from": parsed_from,
                "date_to": parsed_to,
                "selected_publisher": selected_publisher,
                "publishers": sorted(publishers, key=normalize_trend_query),
                "stored_count": stored_count,
                "total_matches": total_matches,
                "source_state": source_state,
                "filter_error": filter_error,
                "scan_notice": scan,
                "topic_url": GOOGLE_NEWS_BUSINESS_TOPIC_URL,
                "today": today,
                "week_ago": today - timedelta(days=6),
                "month_ago": today - timedelta(days=29),
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="business_news.html",
            context=context,
        )

    @app.post("/actions/collect-business-news", response_class=RedirectResponse)
    async def collect_business_news(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            started = manual_scan.start(("gnews_is",))
        except ValueError:
            return RedirectResponse("/business-news?scan=disabled", status_code=303)
        state = "started" if started else "running"
        return RedirectResponse(f"/business-news?scan={state}", status_code=303)

    @app.get("/indicators", response_class=HTMLResponse)
    def indicators_page(
        request: Request,
        refresh: bool = False,
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        report_type: str | None = None,
        source: str | None = None,
    ) -> Response:
        query = (q or "").strip()[:160]
        parsed_from, from_error = _parse_filter_date(date_from, "Başlangıç")
        parsed_to, to_error = _parse_filter_date(date_to, "Bitiş")
        filter_error = from_error or to_error
        if not filter_error and parsed_from and parsed_to and parsed_from > parsed_to:
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."
        selected_type = (report_type or "").strip()[:100]
        selected_source = source if source in SUPPORTING_SOURCE_CODES else ""
        report_rows: list[tuple[Document, Source]] = []
        report_types: set[str] = set()
        source_counts: dict[str, int] = defaultdict(int)
        with session_factory() as session:
            statement = (
                select(Document, Source)
                .join(Source, Source.id == Document.source_id)
                .where(Source.code.in_(SUPPORTING_SOURCE_CODES))
                .order_by(desc(Document.published_at), desc(Document.id))
            )
            if parsed_from is not None:
                statement = statement.where(Document.published_at >= _utc_boundary(parsed_from))
            if parsed_to is not None:
                statement = statement.where(
                    Document.published_at < _utc_boundary(parsed_to, end=True)
                )
            if selected_source:
                statement = statement.where(Source.code == selected_source)
            candidates = list(session.execute(statement).all())
            for row in candidates:
                metadata = row.Document.item_metadata or {}
                type_label = str(
                    metadata.get("report_type")
                    or (
                        "TÜİK haber bülteni"
                        if row.Source.code == "tuik_bulten"
                        else "Faiz ve para politikası"
                    )
                )
                report_types.add(type_label)
                if selected_type and type_label != selected_type:
                    continue
                if query:
                    haystack = normalize_trend_query(
                        f"{row.Document.title} {row.Document.summary_one_line or ''} "
                        f"{metadata.get('period', '')} {type_label}"
                    )
                    if normalize_trend_query(query) not in haystack:
                        continue
                report_rows.append((row.Document, row.Source))
                source_counts[row.Source.code] += 1
                if len(report_rows) >= 250:
                    break
        context = common_context(request, "indicators")
        context.update(
            {
                "request": request,
                "snapshot": get_economic_indicators(force=refresh),
                "reports": report_rows,
                "report_types": sorted(report_types),
                "query": query,
                "date_from": parsed_from,
                "date_to": parsed_to,
                "selected_report_type": selected_type,
                "selected_source": selected_source,
                "filter_error": filter_error,
                "source_counts": source_counts,
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="indicators.html",
            context=context,
        )

    @app.post("/actions/collect-trends", response_class=RedirectResponse)
    async def collect_trends(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        outcome = run_google_trends(session_factory)
        notice = "success" if outcome.status == "success" else "failed"
        return RedirectResponse(f"/trends?collected={notice}", status_code=303)

    def data_quality_response(request: Request, *, check_links: bool = False) -> Response:
        require_admin(request)
        with session_factory() as session:
            report = run_data_quality_audit(session, check_links=check_links)
            unhealthy_sources = list(
                session.scalars(
                    select(Source)
                    .where(Source.health_state.in_(("warning", "error")))
                    .order_by(Source.health_state, Source.name)
                ).all()
            )
        context = common_context(request, "data-quality")
        context.update(
            {
                "request": request,
                "report": report,
                "unhealthy_sources": unhealthy_sources,
                "links_checked": check_links,
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="data_quality.html",
            context=context,
        )

    @app.get("/data-quality", response_class=HTMLResponse)
    def data_quality_page(request: Request) -> Response:
        return data_quality_response(request)

    @app.post("/data-quality/run", response_class=HTMLResponse)
    async def data_quality_with_links(request: Request) -> Response:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        return data_quality_response(request, check_links=True)

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar_page(
        request: Request,
        year: int | None = None,
        month: int | None = None,
        day: str | None = None,
        status: str = "open",
        tax_type: str = "",
        query: str = "",
    ) -> HTMLResponse:
        today = datetime.now(ISTANBUL).date()
        selected_year = year if year and 2020 <= year <= 2100 else today.year
        selected_month = month if month and 1 <= month <= 12 else None
        selected_day, day_error = _parse_filter_date(day, "Takvim günü")
        if selected_day is not None:
            selected_year = selected_day.year
            selected_month = selected_day.month
        allowed_statuses = {"all", "open", "active", "upcoming", "expired"}
        selected_status = status if status in allowed_statuses else "open"
        year_start = date(selected_year, 1, 1)
        year_end = date(selected_year, 12, 31)
        with session_factory() as session:
            all_rows = list(
                session.execute(
                    select(Document, Source)
                    .join(Source, Source.id == Document.source_id)
                    .where(
                        Source.code == "gib_takvim",
                        Document.published_at >= _utc_boundary(year_start),
                        Document.published_at < _utc_boundary(year_end, end=True),
                    )
                    .order_by(Document.published_at, Document.title)
                    .limit(2000)
                ).all()
            )
        events: list[dict[str, object]] = []
        tax_types: set[str] = set()
        active_count = 0
        next_week_count = 0
        normalized_query = normalize_trend_query(query)
        for document, source in all_rows:
            metadata = document.item_metadata or {}
            try:
                start_day = date.fromisoformat(str(metadata.get("start_date", "")))
                deadline = date.fromisoformat(str(metadata.get("deadline", "")))
            except ValueError:
                continue
            event_tax_type = str(metadata.get("tax_type", "")).strip()
            if event_tax_type:
                tax_types.add(event_tax_type)
            reference_day = selected_day or today
            if reference_day > deadline:
                event_status = "expired"
            elif reference_day < start_day:
                event_status = "upcoming"
            else:
                event_status = "active"
            days_left = (deadline - reference_day).days
            if start_day <= today <= deadline:
                active_count += 1
            if 0 <= (deadline - today).days <= 7:
                next_week_count += 1
            duration = max((deadline - start_day).days, 1)
            elapsed = min(max((today - start_day).days, 0), duration)
            event = {
                "document": document,
                "source": source,
                "start": start_day,
                "deadline": deadline,
                "status": event_status,
                "days_left": days_left,
                "progress": round(elapsed / duration * 100),
                "tax_type": event_tax_type,
                "subject": str(metadata.get("subject", "")).strip(),
                "period": str(metadata.get("period", "")).strip(),
                "selected_relation": (
                    "deadline"
                    if selected_day is not None and deadline == selected_day
                    else event_status
                ),
            }
            if selected_day is None:
                if selected_month and deadline.month != selected_month:
                    continue
                if selected_status == "open" and event_status == "expired":
                    continue
                if (
                    selected_status not in {"all", "open"}
                    and event_status != selected_status
                ):
                    continue
            elif event_status == "expired":
                continue
            if tax_type and event_tax_type != tax_type:
                continue
            if normalized_query:
                searchable = normalize_trend_query(
                    " ".join(
                        (
                            document.title,
                            document.summary_one_line or "",
                            event_tax_type,
                            str(event["subject"]),
                            str(event["period"]),
                        )
                    )
                )
                if normalized_query not in searchable:
                    continue
            events.append(event)

        if selected_day is not None:
            relation_order = {"deadline": 0, "active": 1, "upcoming": 2}
            events.sort(
                key=lambda event: (
                    relation_order[str(event["selected_relation"])],
                    (
                        event["deadline"]
                        if event["selected_relation"] != "upcoming"
                        else event["start"]
                    ),
                    str(event["document"].title),
                )
            )

        display_month = selected_month or today.month
        display_year = selected_year
        first_weekday, days_in_month = monthrange(display_year, display_month)
        calendar_days: list[dict[str, object] | None] = [None] * first_weekday
        for day_number in range(1, days_in_month + 1):
            calendar_day = date(display_year, display_month, day_number)
            due_count = 0
            ongoing_count = 0
            for document, _source in all_rows:
                metadata = document.item_metadata or {}
                try:
                    start_value = date.fromisoformat(str(metadata.get("start_date", "")))
                    deadline_value = date.fromisoformat(str(metadata.get("deadline", "")))
                except ValueError:
                    continue
                if deadline_value == calendar_day:
                    due_count += 1
                if start_value <= calendar_day <= deadline_value:
                    ongoing_count += 1
            calendar_query = {
                "year": str(display_year),
                "month": str(display_month),
                "day": calendar_day.isoformat(),
            }
            if tax_type:
                calendar_query["tax_type"] = tax_type
            if query:
                calendar_query["query"] = query
            calendar_days.append(
                {
                    "date": calendar_day,
                    "day": day_number,
                    "due_count": due_count,
                    "ongoing_count": ongoing_count,
                    "is_today": calendar_day == today,
                    "is_selected": calendar_day == selected_day,
                    "url": f"/calendar?{urlencode(calendar_query)}",
                }
            )

        previous_month = display_month - 1 or 12
        previous_year = display_year - 1 if display_month == 1 else display_year
        next_month = display_month + 1 if display_month < 12 else 1
        next_year = display_year + 1 if display_month == 12 else display_year

        def month_url(target_year: int, target_month: int) -> str:
            values = {"year": str(target_year), "month": str(target_month), "status": status}
            if tax_type:
                values["tax_type"] = tax_type
            if query:
                values["query"] = query
            return f"/calendar?{urlencode(values)}"

        month_groups: list[dict[str, object]] = []
        if selected_day is not None:
            relation_labels = (
                ("deadline", "Son günü seçilen tarih olanlar"),
                ("active", "Seçilen tarihte devam edenler"),
                ("upcoming", "Seçilen tarihten sonra başlayacaklar"),
            )
            for relation, label in relation_labels:
                related_events = [
                    event for event in events if event["selected_relation"] == relation
                ]
                if related_events:
                    month_groups.append(
                        {
                            "number": 0,
                            "name": label,
                            "events": related_events,
                            "kind": "relation",
                        }
                    )
        else:
            for month_number in range(1, 13):
                month_events = [
                    event
                    for event in events
                    if event["deadline"].month == month_number
                ]
                if month_events:
                    month_groups.append(
                        {
                            "number": month_number,
                            "name": TURKISH_MONTHS[month_number],
                            "events": month_events,
                            "kind": "month",
                        }
                    )
        context = common_context(request, "calendar")
        context.update(
            {
                "request": request,
                "today": today,
                "selected_year": selected_year,
                "selected_month": selected_month,
                "selected_day": selected_day,
                "day_error": day_error,
                "selected_status": selected_status,
                "selected_tax_type": tax_type,
                "query": query,
                "months": TURKISH_MONTHS,
                "month_groups": month_groups,
                "event_count": len(events),
                "year_event_count": len(all_rows),
                "active_count": active_count,
                "next_week_count": next_week_count,
                "tax_types": sorted(tax_types),
                "display_month": display_month,
                "display_year": display_year,
                "calendar_days": calendar_days,
                "previous_month_url": month_url(previous_year, previous_month),
                "next_month_url": month_url(next_year, next_month),
            }
        )
        return templates.TemplateResponse(request=request, name="calendar.html", context=context)

    @app.get("/publication-calendar", response_class=HTMLResponse)
    def publication_calendar_page(request: Request) -> HTMLResponse:
        today = datetime.now(ISTANBUL).date()
        horizon = today + timedelta(days=120)
        with session_factory() as session:
            documents = document_rows(
                session,
                date_from=today,
                date_to=horizon,
                source_codes=("tuik_takvim",),
                limit=200,
                descending=False,
            )
        week_end = today + timedelta(days=6)
        week_count = sum(
            1
            for document, _source in documents
            if document.published_at is not None
            and document.published_at.replace(tzinfo=UTC).astimezone(ISTANBUL).date()
            <= week_end
        )
        context = common_context(request, "publication_calendar")
        context.update(
            {
                "request": request,
                "today": today,
                "horizon": horizon,
                "documents": documents,
                "week_count": week_count,
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="publication_calendar.html",
            context=context,
        )

    @app.get("/sources", response_class=HTMLResponse)
    def sources_page(request: Request, settings: str | None = None) -> HTMLResponse:
        with session_factory() as session:
            sources = session.scalars(
                select(Source)
                .where(Source.source_type != "demo")
                .order_by(desc(Source.enabled), Source.priority, Source.name)
            ).all()
            runs = session.execute(
                select(Run, Source)
                .join(Source, Source.id == Run.source_id)
                .where(Source.source_type != "demo")
                .order_by(desc(Run.started_at))
                .limit(50)
            ).all()
            alerts = session.scalars(
                select(SourceAlert).order_by(desc(SourceAlert.last_seen_at)).limit(50)
            ).all()
            schedule_presets = session.scalars(
                select(SchedulePreset).order_by(SchedulePreset.name)
            ).all()
            notification_preferences = {
                preference.source_id: preference.enabled
                for preference in session.scalars(
                    select(NotificationSourcePreference)
                ).all()
            }
        context = common_context(request, "sources")
        context.update(
            {
                "request": request,
                "sources": sources,
                "runs": runs,
                "alerts": alerts,
                "manual_scan": manual_scan.snapshot(),
                "settings_notice": settings,
                "schedule_presets": schedule_presets,
                "notification_preferences": notification_preferences,
            }
        )
        return templates.TemplateResponse(request=request, name="sources.html", context=context)

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(
        request: Request,
        source: str | None = None,
        status: str = "all",
        date_from: str | None = None,
        date_to: str | None = None,
        page: int = 1,
    ) -> HTMLResponse:
        require_admin(request)
        today = datetime.now(ISTANBUL).date()
        default_from = today - timedelta(days=6)
        parsed_from, from_error = _parse_filter_date(
            date_from if date_from is not None else default_from.isoformat(),
            "Başlangıç",
        )
        parsed_to, to_error = _parse_filter_date(
            date_to if date_to is not None else today.isoformat(),
            "Bitiş",
        )
        filter_error = from_error or to_error
        if not filter_error and parsed_from and parsed_to and parsed_from > parsed_to:
            filter_error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."
        allowed_statuses = {"all", "success", "error", "running"}
        selected_status = status if status in allowed_statuses else "all"
        selected_source = (source or "").strip()
        page = max(1, page)
        page_size = 100

        with session_factory() as session:
            sources = session.scalars(
                select(Source)
                .where(Source.source_type != "demo")
                .order_by(Source.name)
            ).all()
            source_codes = {item.code for item in sources}
            if selected_source and selected_source not in source_codes:
                filter_error = "Geçersiz kaynak seçimi."

            base_conditions: list[object] = [Source.source_type != "demo"]
            if not filter_error:
                if selected_source:
                    base_conditions.append(Source.code == selected_source)
                if parsed_from is not None:
                    base_conditions.append(Run.started_at >= _utc_boundary(parsed_from))
                if parsed_to is not None:
                    base_conditions.append(
                        Run.started_at < _utc_boundary(parsed_to, end=True)
                    )
            conditions = list(base_conditions)
            if not filter_error and selected_status != "all":
                conditions.append(Run.status == selected_status)

            count_statement = (
                select(func.count())
                .select_from(Run)
                .join(Source, Source.id == Run.source_id)
                .where(*conditions)
            )
            total = 0 if filter_error else int(session.scalar(count_statement) or 0)
            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, total_pages)
            rows = []
            if not filter_error:
                raw_rows = session.execute(
                    select(Run, Source)
                    .join(Source, Source.id == Run.source_id)
                    .where(*conditions)
                    .order_by(desc(Run.started_at))
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                ).all()
                rows = [
                    {
                        "run": run,
                        "source": run_source,
                        "error_message": redact_text(run.error_message or ""),
                    }
                    for run, run_source in raw_rows
                ]

            def status_count(value: str) -> int:
                if filter_error:
                    return 0
                statement = (
                    select(func.count())
                    .select_from(Run)
                    .join(Source, Source.id == Run.source_id)
                    .where(*base_conditions, Run.status == value)
                )
                return int(session.scalar(statement) or 0)

            success_count = status_count("success")
            error_count = status_count("error")
            running_count = status_count("running")

            new_items = 0
            if not filter_error:
                new_items = int(
                    session.scalar(
                        select(func.coalesce(func.sum(Run.items_new), 0))
                        .select_from(Run)
                        .join(Source, Source.id == Run.source_id)
                        .where(*conditions)
                    )
                    or 0
                )

        query_values = {
            "source": selected_source,
            "status": selected_status,
            "date_from": parsed_from.isoformat() if parsed_from else "",
            "date_to": parsed_to.isoformat() if parsed_to else "",
        }

        def page_url(target: int) -> str:
            return f"/runs?{urlencode({**query_values, 'page': target})}"

        context = common_context(request, "runs")
        context.update(
            {
                "request": request,
                "sources": sources,
                "rows": rows,
                "selected_source": selected_source,
                "selected_status": selected_status,
                "date_from": parsed_from,
                "date_to": parsed_to,
                "filter_error": filter_error,
                "total": total,
                "success_count": success_count,
                "error_count": error_count,
                "running_count": running_count,
                "new_items": new_items,
                "page": page,
                "total_pages": total_pages,
                "previous_url": page_url(page - 1) if page > 1 else None,
                "next_url": page_url(page + 1) if page < total_pages else None,
                "today": today,
                "week_ago": default_from,
                "month_ago": today - timedelta(days=29),
            }
        )
        return templates.TemplateResponse(request=request, name="runs.html", context=context)

    @app.get("/notifications", response_class=HTMLResponse)
    def notifications_page(request: Request, notice: str | None = None) -> HTMLResponse:
        require_admin(request)
        with session_factory.begin() as session:
            settings = get_notification_settings(session)
            sources = session.scalars(
                select(Source)
                .where(Source.source_type != "demo")
                .order_by(Source.priority, Source.name)
            ).all()
            source_preferences = {
                source.id: source_notifications_enabled(session, source.id)
                for source in sources
            }
            deliveries = session.execute(
                select(NotificationDelivery, SourceAlert, Source)
                .join(SourceAlert, SourceAlert.id == NotificationDelivery.alert_id)
                .join(Source, Source.id == SourceAlert.source_id)
                .order_by(desc(NotificationDelivery.updated_at))
                .limit(25)
            ).all()
            digests = session.scalars(
                select(DigestDelivery)
                .order_by(desc(DigestDelivery.digest_date))
                .limit(10)
            ).all()
        context = common_context(request, "notifications")
        context.update(
            {
                "request": request,
                "settings": settings,
                "sources": sources,
                "source_preferences": source_preferences,
                "deliveries": deliveries,
                "digests": digests,
                "smtp_password_configured": smtp_password_configured(),
                "smtp_password_env": SMTP_PASSWORD_ENV,
                "notice": notice,
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="notifications.html",
            context=context,
        )

    @app.post("/notifications/settings", response_class=RedirectResponse)
    async def update_notification_settings(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            smtp_port = int(form.get("smtp_port", "587"))
            digest_hour = int(form.get("digest_hour", "8"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Port ve özet saati sayı olmalı") from exc
        if not 1 <= smtp_port <= 65535:
            raise HTTPException(status_code=400, detail="SMTP portu geçersiz")
        if not 0 <= digest_hour <= 23:
            raise HTTPException(status_code=400, detail="Özet saati 0-23 arasında olmalı")
        recipient = form.get("recipient_email", "").strip()
        sender = form.get("sender_email", "").strip()
        username = form.get("smtp_username", "").strip()
        host = form.get("smtp_host", "").strip()
        email_enabled = form.get("email_enabled") == "on"
        digest_enabled = form.get("digest_enabled") == "on"
        if email_enabled and ("@" not in recipient or not host or "@" not in sender):
            raise HTTPException(
                status_code=400,
                detail="E-posta için geçerli alıcı, gönderen ve SMTP sunucusu gerekli",
            )
        if digest_enabled and not email_enabled:
            raise HTTPException(
                status_code=400,
                detail="Sabah özeti için e-posta bildirimi açık olmalı",
            )
        with session_factory.begin() as session:
            settings = get_notification_settings(session)
            settings.in_app_enabled = form.get("in_app_enabled") == "on"
            settings.email_enabled = email_enabled
            settings.digest_enabled = digest_enabled
            settings.recipient_email = recipient or None
            settings.smtp_host = host or None
            settings.smtp_port = smtp_port
            settings.smtp_username = username or None
            settings.sender_email = sender or None
            settings.smtp_use_tls = form.get("smtp_use_tls") == "on"
            settings.digest_hour = digest_hour
        return RedirectResponse("/notifications?notice=saved", status_code=303)

    @app.post("/notifications/test", response_class=RedirectResponse)
    async def test_notification_email(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            send_test_email(session_factory)
        except Exception:
            logger.exception("Test e-postası gönderilemedi")
            return RedirectResponse("/notifications?notice=test-failed", status_code=303)
        return RedirectResponse("/notifications?notice=test-sent", status_code=303)

    @app.post("/notifications/digest", response_class=RedirectResponse)
    async def send_digest_now(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        sent = send_daily_digest(session_factory, force=True)
        notice = "digest-sent" if sent else "digest-failed"
        return RedirectResponse(f"/notifications?notice={notice}", status_code=303)

    @app.get("/maintenance", response_class=HTMLResponse)
    def maintenance_page(request: Request, notice: str | None = None) -> HTMLResponse:
        require_admin(request)
        database = database_path(session_factory)
        backups_dir, logs_dir = data_directories(session_factory)
        with session_factory.begin() as session:
            maintenance_settings = get_settings(session)
            counts = {
                "documents": session.scalar(select(func.count(Document.id))) or 0,
                "trend_runs": session.scalar(select(func.count(TrendRun.id))) or 0,
                "trend_observations": session.scalar(
                    select(func.count(TrendObservation.id))
                )
                or 0,
            }
        log_files = [path for path in logs_dir.iterdir() if path.is_file()]
        startup_supported, startup_enabled = startup_status()
        context = common_context(request, "maintenance")
        context.update(
            {
                "request": request,
                "settings": maintenance_settings,
                "backups": list_backups(session_factory),
                "database_size": database.stat().st_size if database.exists() else 0,
                "backup_directory": backups_dir,
                "log_size": sum(path.stat().st_size for path in log_files),
                "log_count": len(log_files),
                "counts": counts,
                "notice": notice,
                "startup_supported": startup_supported,
                "startup_enabled": startup_enabled,
            }
        )
        return templates.TemplateResponse(
            request=request,
            name="maintenance.html",
            context=context,
        )

    @app.post("/maintenance/startup", response_class=RedirectResponse)
    async def update_startup_setting(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            set_startup_enabled(form.get("startup_enabled") == "on")
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse("/maintenance?notice=startup-saved", status_code=303)

    @app.post("/maintenance/diagnostics")
    async def download_diagnostic_bundle(request: Request) -> FileResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        database = database_path(session_factory)
        data_dir = database.parent
        paths = AppPaths(
            data_dir=data_dir,
            database=database,
            logs_dir=data_dir / "logs",
            diagnostics_dir=data_dir / "diagnostics",
            backups_dir=data_dir / "backups",
        ).ensure()
        bundle = create_diagnostic_bundle(paths, session_factory)
        return FileResponse(
            bundle,
            media_type="application/zip",
            filename=bundle.name,
            background=BackgroundTask(bundle.unlink, missing_ok=True),
        )

    @app.post("/maintenance/backups", response_class=RedirectResponse)
    async def create_backup_action(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        create_database_backup(session_factory)
        run_cleanup(session_factory)
        return RedirectResponse("/maintenance?notice=backup-created", status_code=303)

    @app.get("/maintenance/backups/{backup_name}/download")
    def download_backup(request: Request, backup_name: str) -> FileResponse:
        require_admin(request)
        try:
            path = resolve_backup(session_factory, backup_name)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail="Yedek bulunamadı") from exc
        return FileResponse(
            path,
            media_type="application/vnd.sqlite3",
            filename=path.name,
        )

    @app.post(
        "/maintenance/backups/{backup_name}/restore",
        response_class=RedirectResponse,
    )
    async def restore_backup_action(
        request: Request,
        backup_name: str,
    ) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        if form.get("confirm") != "yes":
            raise HTTPException(status_code=400, detail="Geri yükleme onayı gerekli")
        if manual_scan.snapshot().running:
            raise HTTPException(
                status_code=409,
                detail="Kaynak taraması sürerken geri yükleme yapılamaz",
            )
        scheduler_was_running = scheduler is not None and scheduler.running
        if scheduler_was_running:
            scheduler.pause()
        try:
            restore_database_backup(session_factory, backup_name)
            if scheduler is not None:
                for source_code in load_effective_catalog(session_factory):
                    refresh_source_job(scheduler, session_factory, source_code)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if scheduler_was_running:
                scheduler.resume()
        return RedirectResponse("/maintenance?notice=backup-restored", status_code=303)

    @app.post(
        "/maintenance/backups/{backup_name}/delete",
        response_class=RedirectResponse,
    )
    async def delete_backup_action(
        request: Request,
        backup_name: str,
    ) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            delete_backup(session_factory, backup_name)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail="Yedek bulunamadı") from exc
        return RedirectResponse("/maintenance?notice=backup-deleted", status_code=303)

    @app.post("/maintenance/settings", response_class=RedirectResponse)
    async def update_maintenance_settings(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        try:
            backup_count = int(form.get("backup_retention_count", ""))
            log_days = int(form.get("log_retention_days", ""))
            trends_days = int(form.get("trends_retention_days", ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Bakım değerleri sayı olmalı") from exc
        if not 1 <= backup_count <= 365:
            raise HTTPException(status_code=400, detail="Yedek sayısı 1-365 arasında olmalı")
        if not 1 <= log_days <= 3650:
            raise HTTPException(status_code=400, detail="Log süresi 1-3650 gün arasında olmalı")
        if not 0 <= trends_days <= 3650:
            raise HTTPException(
                status_code=400,
                detail="Trends süresi 0-3650 gün arasında olmalı",
            )
        with session_factory.begin() as session:
            maintenance_settings = get_settings(session)
            maintenance_settings.automatic_backup_enabled = (
                form.get("automatic_backup_enabled") == "on"
            )
            maintenance_settings.backup_retention_count = backup_count
            maintenance_settings.log_retention_days = log_days
            maintenance_settings.trends_retention_days = trends_days
        run_cleanup(session_factory)
        return RedirectResponse("/maintenance?notice=settings-saved", status_code=303)

    @app.post("/maintenance/cleanup", response_class=RedirectResponse)
    async def cleanup_action(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        run_cleanup(session_factory)
        return RedirectResponse("/maintenance?notice=cleanup-complete", status_code=303)

    @app.post("/schedule-presets", response_class=RedirectResponse)
    async def create_schedule_preset(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        name = form.get("name", "").strip()
        if not name or len(name) > 80:
            raise HTTPException(status_code=400, detail="Plan adı 1-80 karakter olmalı")
        try:
            selected_days = ",".join(
                day
                for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                if form.get(f"day_{day}")
            )
            expression = _build_custom_schedule(
                form.get("minute", ""),
                form.get("hours", ""),
                selected_days or form.get("days", ""),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session_factory.begin() as session:
            existing = session.scalar(
                select(SchedulePreset).where(SchedulePreset.name == name)
            )
            if existing is None:
                existing = SchedulePreset(name=name, cron_expression=expression)
                session.add(existing)
            else:
                previous_expression = existing.cron_expression
                existing.cron_expression = expression
                for source in session.scalars(
                    select(Source).where(Source.schedule == previous_expression)
                ):
                    source.schedule = expression
                    if scheduler is not None:
                        session.info.setdefault("refresh_source_codes", []).append(source.code)
            refresh_codes = tuple(session.info.get("refresh_source_codes", []))
        if scheduler is not None:
            for source_code in refresh_codes:
                refresh_source_job(scheduler, session_factory, source_code)
        return RedirectResponse("/sources?settings=preset-saved", status_code=303)

    @app.post("/schedule-presets/{preset_id}/delete", response_class=RedirectResponse)
    async def delete_schedule_preset(
        request: Request,
        preset_id: int,
    ) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        with session_factory.begin() as session:
            preset = session.get(SchedulePreset, preset_id)
            if preset is None:
                raise HTTPException(status_code=404, detail="Tarama planı bulunamadı")
            session.delete(preset)
        return RedirectResponse("/sources?settings=preset-deleted", status_code=303)

    @app.post("/sources/{source_code}/settings", response_class=RedirectResponse)
    async def update_source_settings(
        request: Request,
        source_code: str,
    ) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        enabled = form.get("enabled", "").lower() in {"1", "true", "on"}
        notifications_enabled = form.get("notifications_enabled", "").lower() in {
            "1",
            "true",
            "on",
        }
        preset_value = form.get("schedule_preset", "keep")
        if preset_value not in {"keep", "manual"} and not preset_value.startswith(
            "preset:"
        ):
            raise HTTPException(status_code=400, detail="Geçersiz tarama sıklığı")
        with session_factory.begin() as session:
            source = session.scalar(select(Source).where(Source.code == source_code))
            if source is None or source.source_type == "demo":
                raise HTTPException(status_code=404, detail="Kaynak bulunamadı")
            source.enabled = enabled
            set_source_notifications(session, source.id, notifications_enabled)
            if preset_value == "manual":
                source.schedule = None
            elif preset_value.startswith("preset:"):
                try:
                    preset_id = int(preset_value.removeprefix("preset:"))
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400, detail="Geçersiz tarama planı"
                    ) from exc
                preset = session.get(SchedulePreset, preset_id)
                if preset is None:
                    raise HTTPException(status_code=400, detail="Tarama planı bulunamadı")
                source.schedule = preset.cron_expression
        if scheduler is not None:
            refresh_source_job(scheduler, session_factory, source_code)
        logger.info(
            "Kaynak ayarı güncellendi: source=%s enabled=%s preset=%s",
            source_code,
            enabled,
            preset_value,
        )
        return RedirectResponse("/sources?settings=updated", status_code=303)

    @app.get("/filters/{filter_id}/apply", response_class=RedirectResponse)
    def apply_saved_filter(request: Request, filter_id: int) -> RedirectResponse:
        user = require_user(request)
        with session_factory() as session:
            saved_filter = session.scalar(
                select(SavedFilter).where(
                    SavedFilter.id == filter_id,
                    SavedFilter.user_id == user.id,
                )
            )
            if saved_filter is None:
                raise HTTPException(status_code=404, detail="Kayıtlı filtre bulunamadı")
            destination = saved_filter_url(saved_filter)
        return RedirectResponse(destination, status_code=303)

    @app.post("/filters/save", response_class=RedirectResponse)
    async def save_filter(request: Request) -> RedirectResponse:
        user = require_user(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        page_scope = form.get("page_scope", "")
        if page_scope not in {"today", "items"}:
            raise HTTPException(status_code=400, detail="Geçersiz filtre sayfası")
        name = form.get("filter_name", "").strip()
        if not name or len(name) > 80:
            raise HTTPException(status_code=400, detail="Filtre adı 1-80 karakter olmalı")

        raw_source_codes = form.get("source_codes", "")
        requested_source_codes = list(
            dict.fromkeys(
                code.strip() for code in raw_source_codes.split(",") if code.strip()
            )
        )
        hide_calendars = form.get("hide_calendars", "").lower() in {
            "1",
            "true",
            "on",
        }
        event_status = form.get("event_status", "all")
        if event_status not in EVENT_WORKFLOW_STATUSES | {"all"}:
            raise HTTPException(status_code=400, detail="Geçersiz olay durumu")
        raw_date_from = form.get("date_from", "").strip() or None
        raw_date_to = form.get("date_to", "").strip() or None
        parsed_date_from, date_from_error = _parse_filter_date(raw_date_from, "Başlangıç")
        parsed_date_to, date_to_error = _parse_filter_date(raw_date_to, "Bitiş")
        if page_scope == "today":
            parsed_date_from = None
            parsed_date_to = None
        if date_from_error or date_to_error:
            raise HTTPException(status_code=400, detail=date_from_error or date_to_error)
        if parsed_date_from and parsed_date_to and parsed_date_from > parsed_date_to:
            raise HTTPException(
                status_code=400,
                detail="Başlangıç tarihi bitiş tarihinden sonra olamaz",
            )

        requested_default = form.get("make_default", "").lower() in {
            "1",
            "true",
            "on",
        }
        with session_factory.begin() as session:
            valid_source_codes = set(
                session.scalars(select(Source.code).where(Source.enabled.is_(True))).all()
            )
            if not set(requested_source_codes).issubset(valid_source_codes):
                raise HTTPException(status_code=400, detail="Geçersiz kaynak seçimi")
            source_codes = (
                []
                if set(requested_source_codes) == valid_source_codes
                else requested_source_codes
            )
            existing_filter = session.scalar(
                select(SavedFilter).where(
                    SavedFilter.user_id == user.id,
                    SavedFilter.page_scope == page_scope,
                    SavedFilter.name == name,
                )
            )
            has_any_filter = (
                session.scalar(
                    select(SavedFilter.id)
                    .where(
                        SavedFilter.user_id == user.id,
                        SavedFilter.page_scope == page_scope,
                    )
                    .limit(1)
                )
                is not None
            )
            make_default = requested_default or not has_any_filter
            if existing_filter is not None and existing_filter.is_default:
                make_default = True
            if make_default:
                for item in session.scalars(
                    select(SavedFilter).where(
                        SavedFilter.user_id == user.id,
                        SavedFilter.page_scope == page_scope,
                    )
                ):
                    item.is_default = False
            if existing_filter is None:
                existing_filter = SavedFilter(
                    user_id=user.id,
                    name=name,
                    page_scope=page_scope,
                )
                session.add(existing_filter)
            existing_filter.source_codes = source_codes
            existing_filter.hide_calendars = hide_calendars
            existing_filter.event_status = event_status
            existing_filter.date_from = (
                parsed_date_from.isoformat() if parsed_date_from is not None else None
            )
            existing_filter.date_to = (
                parsed_date_to.isoformat() if parsed_date_to is not None else None
            )
            existing_filter.is_default = make_default
            existing_filter.updated_at = utc_now()
            session.flush()
            destination = saved_filter_url(existing_filter)
        return RedirectResponse(destination, status_code=303)

    @app.post("/events/{event_id}/status", response_class=RedirectResponse)
    async def update_event_status(
        request: Request,
        event_id: int,
    ) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        event_status = form.get("status", "")
        if event_status not in EVENT_WORKFLOW_STATUSES:
            raise HTTPException(status_code=400, detail="Geçersiz olay durumu")
        with session_factory.begin() as session:
            event = session.get(Event, event_id)
            if event is None:
                raise HTTPException(status_code=404, detail="Olay bulunamadı")
            event.status = event_status
        logger.info("Olay durumu güncellendi: event_id=%s status=%s", event_id, event_status)
        return RedirectResponse(_safe_next_path(form.get("next")), status_code=303)

    @app.post("/filters/{filter_id}/default", response_class=RedirectResponse)
    async def make_filter_default(request: Request, filter_id: int) -> RedirectResponse:
        user = require_user(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        with session_factory.begin() as session:
            saved_filter = session.scalar(
                select(SavedFilter).where(
                    SavedFilter.id == filter_id,
                    SavedFilter.user_id == user.id,
                )
            )
            if saved_filter is None:
                raise HTTPException(status_code=404, detail="Kayıtlı filtre bulunamadı")
            for item in session.scalars(
                select(SavedFilter).where(
                    SavedFilter.user_id == user.id,
                    SavedFilter.page_scope == saved_filter.page_scope,
                )
            ):
                item.is_default = item.id == saved_filter.id
            destination = saved_filter_url(saved_filter)
        return RedirectResponse(destination, status_code=303)

    @app.post("/filters/{filter_id}/delete", response_class=RedirectResponse)
    async def delete_saved_filter(request: Request, filter_id: int) -> RedirectResponse:
        user = require_user(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        with session_factory.begin() as session:
            saved_filter = session.scalar(
                select(SavedFilter).where(
                    SavedFilter.id == filter_id,
                    SavedFilter.user_id == user.id,
                )
            )
            if saved_filter is None:
                raise HTTPException(status_code=404, detail="Kayıtlı filtre bulunamadı")
            page_scope = saved_filter.page_scope
            was_default = saved_filter.is_default
            session.delete(saved_filter)
            session.flush()
            replacement = None
            if was_default:
                replacement = session.scalar(
                    select(SavedFilter)
                    .where(
                        SavedFilter.user_id == user.id,
                        SavedFilter.page_scope == page_scope,
                    )
                    .order_by(SavedFilter.created_at, SavedFilter.id)
                    .limit(1)
                )
                if replacement is not None:
                    replacement.is_default = True
            destination = (
                saved_filter_url(replacement)
                if replacement is not None
                else ("/?clear=1" if page_scope == "today" else "/items?clear=1")
            )
        return RedirectResponse(destination, status_code=303)

    @app.post("/actions/collect-all", response_class=RedirectResponse)
    async def collect_all_sources(request: Request) -> RedirectResponse:
        require_admin(request)
        form = await _urlencoded_form(request)
        require_csrf(request, form.get("csrf_token"))
        raw_source_codes = form.get("source_codes")
        source_codes = None
        if raw_source_codes is not None:
            source_codes = tuple(
                dict.fromkeys(
                    code.strip() for code in raw_source_codes.split(",") if code.strip()
                )
            )
            if not source_codes:
                raise HTTPException(
                    status_code=400,
                    detail="Taramak için en az bir kaynak seçin",
                )
            with session_factory() as session:
                valid_codes = set(
                    session.scalars(
                        select(Source.code).where(
                            Source.enabled.is_(True),
                            Source.source_type != "demo",
                        )
                    ).all()
                )
            if not set(source_codes).issubset(valid_codes):
                raise HTTPException(status_code=400, detail="Geçersiz kaynak seçimi")
        started = (
            manual_scan.start()
            if source_codes is None
            else manual_scan.start(source_codes)
        )
        state = "started" if started else "running"
        return RedirectResponse(url=f"/sources?scan={state}", status_code=303)

    @app.get("/api/manual-scan")
    def manual_scan_status() -> dict[str, object]:
        snapshot = manual_scan.snapshot()
        return {
            "running": snapshot.running,
            "started_at": snapshot.started_at,
            "finished_at": snapshot.finished_at,
            "current_source": snapshot.current_source,
            "total": snapshot.total,
            "completed": snapshot.completed,
            "succeeded": snapshot.succeeded,
            "failed": snapshot.failed,
            "skipped": snapshot.skipped,
        }

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "version": __version__,
            "scheduler": "running" if scheduler is not None and scheduler.running else "disabled",
        }

    @app.get("/api/sources")
    def source_health(request: Request) -> list[dict[str, object]]:
        require_admin(request)
        with session_factory() as session:
            sources = session.scalars(
                select(Source).where(Source.source_type != "demo").order_by(Source.code)
            ).all()
            return [
                {
                    "code": source.code,
                    "name": source.name,
                    "enabled": source.enabled,
                    "health": source.health_state,
                    "consecutive_failures": source.consecutive_failures,
                    "consecutive_empty_runs": source.consecutive_empty_runs,
                    "last_run_at": source.last_run_at,
                    "last_success_at": source.last_success_at,
                    "last_error_kind": source.last_error_kind,
                    "last_error_message": source.last_error_message,
                }
                for source in sources
            ]

    return app
