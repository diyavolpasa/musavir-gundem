from __future__ import annotations

import argparse
import getpass
import logging

import uvicorn
from sqlalchemy import select

from app.collectors.base import DemoCollector
from app.db.models import User
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.diagnostics import create_diagnostic_bundle
from app.logging_config import configure_logging
from app.paths import get_paths
from app.scheduler_service import build_scheduler
from app.security.auth import UserInputError, change_password, create_user
from app.services.collector_runner import CollectorRunner, SourceDefinition
from app.services.event_processing import rebuild_events, synchronize_events
from app.services.google_trends import run_google_trends
from app.services.manual_scan import ManualScanService
from app.services.source_execution import run_catalog_entry
from app.source_catalog import load_catalog, sync_catalog
from app.web.app import create_app

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="musavir-gundem")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db", help="Veritabanını hazırlar")
    subparsers.add_parser("demo", help="Örnek collector çalıştırır")
    subparsers.add_parser("diagnostics", help="Maskelenmiş tanılama paketi üretir")
    collect = subparsers.add_parser("collect", help="Yapılandırılmış bir kaynağı çalıştırır")
    collect.add_argument("source", help="Kaynak kodu (ör. gib_duyuru)")
    subparsers.add_parser("collect-all", help="Bütün etkin kaynakları sırayla çalıştırır")
    subparsers.add_parser(
        "trends-collect",
        help="Google Trends İş ve Finans görünümünü arşivler",
    )
    subparsers.add_parser(
        "events-rebuild",
        help="Olay gruplarını ve önem puanlarını yeniden oluşturur",
    )
    user_add = subparsers.add_parser("user-add", help="Yeni kullanıcı oluşturur")
    user_add.add_argument("username", help="Kullanıcı adı")
    user_add.add_argument("--role", choices=("admin", "viewer"), default="viewer")
    user_add.add_argument("--display-name", help="Ekranda gösterilecek ad")
    user_password = subparsers.add_parser("user-password", help="Kullanıcı şifresini değiştirir")
    user_password.add_argument("username", help="Kullanıcı adı")
    subparsers.add_parser("user-list", help="Kullanıcıları listeler")
    serve = subparsers.add_parser("serve", help="Yerel dashboard'u çalıştırır")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    paths = get_paths()
    configure_logging(paths.logs_dir)
    engine = create_sqlite_engine(paths.database)
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    sync_catalog(session_factory)

    if args.command == "init-db":
        logger.info("Veritabanı hazır: %s", paths.database)
    elif args.command == "demo":
        outcome = CollectorRunner(session_factory).run(
            SourceDefinition(
                code="demo",
                name="Altyapı Kontrol Kaynağı",
                source_type="demo",
                enabled=False,
                empty_result_policy="warn",
            ),
            DemoCollector(),
        )
        logger.info("Demo sonucu: run_id=%s status=%s", outcome.run_id, outcome.status)
    elif args.command == "diagnostics":
        bundle = create_diagnostic_bundle(paths, session_factory)
        logger.info("Tanılama paketi hazır: %s", bundle)
    elif args.command == "collect":
        catalog = load_catalog()
        if args.source not in catalog:
            raise SystemExit(f"Bilinmeyen kaynak: {args.source}")
        entry = catalog[args.source]
        outcome = run_catalog_entry(session_factory, entry)
        assert outcome is not None
        logger.info(
            "Kaynak sonucu: source=%s run_id=%s status=%s bulunan=%d yeni=%d",
            args.source,
            outcome.run_id,
            outcome.status,
            len(outcome.items),
            outcome.items_new,
        )
        if outcome.status != "success":
            raise SystemExit(1)
    elif args.command == "collect-all":
        service = ManualScanService(session_factory)
        service.start()
        service.wait()
        snapshot = service.snapshot()
        logger.info(
            "Toplu tarama tamamlandı: başarılı=%d hatalı=%d atlanan=%d",
            snapshot.succeeded,
            snapshot.failed,
            snapshot.skipped,
        )
        if snapshot.failed:
            raise SystemExit(1)
    elif args.command == "trends-collect":
        outcome = run_google_trends(session_factory)
        logger.info(
            "Google Trends sonucu: run_id=%s status=%s bulunan=%d",
            outcome.run_id,
            outcome.status,
            outcome.items_found,
        )
        if outcome.status != "success":
            raise SystemExit(1)
    elif args.command == "events-rebuild":
        count = rebuild_events(session_factory)
        logger.info("Olay dizini yeniden oluşturuldu; işlenen kayıt=%d", count)
    elif args.command == "user-add":
        password = _prompt_password()
        try:
            user = create_user(
                session_factory,
                username=args.username,
                password=password,
                role=args.role,
                display_name=args.display_name,
            )
        except UserInputError as exc:
            raise SystemExit(str(exc)) from exc
        logger.info("Kullanıcı oluşturuldu: id=%s role=%s", user.id, user.role)
    elif args.command == "user-password":
        password = _prompt_password()
        try:
            change_password(
                session_factory,
                username=args.username,
                password=password,
            )
        except UserInputError as exc:
            raise SystemExit(str(exc)) from exc
        logger.info("Kullanıcı şifresi değiştirildi; mevcut oturumlar kapatıldı")
    elif args.command == "user-list":
        with session_factory() as session:
            users = session.scalars(select(User).order_by(User.username_normalized)).all()
        if not users:
            print("Henüz kullanıcı yok.")
        for user in users:
            state = "aktif" if user.active else "kapalı"
            print(f"{user.username}\t{user.role}\t{state}\t{user.display_name}")
    elif args.command == "serve":
        processed = synchronize_events(session_factory)
        if processed:
            logger.info("Geçmiş kayıtlar olaylara bağlandı; işlenen=%d", processed)
        scheduler = build_scheduler(session_factory)
        uvicorn.run(
            create_app(session_factory, scheduler=scheduler),
            host=args.host,
            port=args.port,
            log_config=None,
        )


def _prompt_password() -> str:
    password = getpass.getpass("Yeni şifre: ")
    confirmation = getpass.getpass("Yeni şifre (tekrar): ")
    if password != confirmation:
        raise SystemExit("Şifreler eşleşmiyor.")
    return password


if __name__ == "__main__":
    main()

