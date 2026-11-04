from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Source
from app.db.session import create_session_factory, create_sqlite_engine, initialize_database
from app.security.auth import UserInputError, create_user, hash_password, verify_password
from app.services.manual_scan import ManualScanSnapshot
from app.web.app import create_app


def test_password_hash_is_salted_and_verifiable() -> None:
    first = hash_password("uzun-ve-guvenli-sifre")
    second = hash_password("uzun-ve-guvenli-sifre")

    assert first != second
    assert "uzun-ve-guvenli-sifre" not in first
    assert verify_password("uzun-ve-guvenli-sifre", first) is True
    assert verify_password("yanlis-bir-parola", first) is False


def test_password_minimum_length_is_eight_characters() -> None:
    assert verify_password("12345678", hash_password("12345678")) is True

    try:
        hash_password("1234567")
    except UserInputError as exc:
        assert "en az 8 karakter" in str(exc)
    else:
        raise AssertionError("Yedi karakterlik şifre reddedilmeliydi")


def test_no_user_blocks_dashboard_and_offers_local_setup(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "empty-auth.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)

    with TestClient(create_app(factory)) as client:
        page = client.get("/", follow_redirects=False)
        required = client.get("/setup-required", follow_redirects=False)
        setup = client.get("/setup")

    assert page.status_code == 303
    assert page.headers["location"] == "/setup-required"
    assert required.status_code == 303
    assert required.headers["location"] == "/setup"
    assert setup.status_code == 200
    assert "İlk yönetici hesabı" in setup.text


def test_first_admin_can_be_created_only_from_local_setup(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "first-admin.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)

    with TestClient(create_app(factory)) as client:
        remote = client.post(
            "/setup",
            headers={"cf-connecting-ip": "203.0.113.10"},
            data={
                "username": "owner",
                "display_name": "Owner",
                "password": "guvenli-sifre",
                "password_confirmation": "guvenli-sifre",
            },
        )
        created = client.post(
            "/setup",
            data={
                "username": "owner",
                "display_name": "Owner",
                "password": "guvenli-sifre",
                "password_confirmation": "guvenli-sifre",
            },
            follow_redirects=False,
        )
        setup_again = client.get("/setup", follow_redirects=False)

    assert remote.status_code == 403
    assert created.status_code == 303
    assert created.headers["location"] == "/login?created=1"
    assert setup_again.status_code == 303
    assert setup_again.headers["location"] == "/login"


class _FakeManualScan:
    started = False
    selected: tuple[str, ...] | None = None

    def start(self, source_codes: tuple[str, ...] | None = None) -> bool:
        self.started = True
        self.selected = source_codes
        return True

    def snapshot(self) -> ManualScanSnapshot:
        return ManualScanSnapshot()


def _auth_client(tmp_path: Path, *, role: str) -> tuple[TestClient, _FakeManualScan]:
    engine = create_sqlite_engine(tmp_path / f"{role}.sqlite3")
    initialize_database(engine)
    factory = create_session_factory(engine)
    create_user(
        factory,
        username=role,
        password="ornek-guvenli-sifre-2026",
        role=role,
        display_name="Test Kullanıcısı",
    )
    with factory.begin() as session:
        session.add_all(
            [
                Source(code="first", name="Birinci Kaynak", source_type="test"),
                Source(code="second", name="İkinci Kaynak", source_type="test"),
            ]
        )
    manual_scan = _FakeManualScan()
    app = create_app(factory, manual_scan_service=manual_scan)  # type: ignore[arg-type]
    return TestClient(app), manual_scan


def _login(client: TestClient, username: str) -> None:
    response = client.post(
        "/login",
        data={"username": username, "password": "ornek-guvenli-sifre-2026", "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "musavir_session=" in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=lax" in response.headers["set-cookie"]


def test_login_logout_and_security_headers(tmp_path: Path) -> None:
    client, _manual_scan = _auth_client(tmp_path, role="admin")
    with client:
        unauthorized = client.get("/items", follow_redirects=False)
        assert unauthorized.status_code == 303
        assert unauthorized.headers["location"].startswith("/login?next=")

        failed = client.post(
            "/login",
            data={"username": "admin", "password": "yanlis-sifre"},
        )
        assert failed.status_code == 401
        assert "Kullanıcı adı veya şifre hatalı" in failed.text

        _login(client, "admin")
        page = client.get("/")
        assert page.status_code == 200
        assert "Test Kullanıcısı" in page.text
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["cache-control"] == "no-store"

        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert csrf is not None
        logout = client.post(
            "/logout",
            data={"csrf_token": csrf.group(1)},
            follow_redirects=False,
        )
        assert logout.status_code == 303
        assert logout.headers["location"] == "/login"


def test_viewer_cannot_start_manual_scan(tmp_path: Path) -> None:
    client, manual_scan = _auth_client(tmp_path, role="viewer")
    with client:
        _login(client, "viewer")
        sources = client.get("/sources")
        assert "Salt okunur erişim" in sources.text
        assert "Tüm kaynakları tara" not in sources.text

        forbidden = client.post("/actions/collect-all", data={"csrf_token": "invalid"})
        assert forbidden.status_code == 403
        assert manual_scan.started is False


def test_admin_manual_scan_requires_valid_csrf(tmp_path: Path) -> None:
    client, manual_scan = _auth_client(tmp_path, role="admin")
    with client:
        _login(client, "admin")
        sources = client.get("/sources")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', sources.text)
        assert csrf is not None

        rejected = client.post("/actions/collect-all", data={"csrf_token": "invalid"})
        assert rejected.status_code == 403
        assert manual_scan.started is False

        accepted = client.post(
            "/actions/collect-all",
            data={"csrf_token": csrf.group(1)},
            follow_redirects=False,
        )
        assert accepted.status_code == 303
        assert manual_scan.started is True

        selected = client.post(
            "/actions/collect-all",
            data={"csrf_token": csrf.group(1), "source_codes": "second"},
            follow_redirects=False,
        )
        assert selected.status_code == 303
        assert manual_scan.selected == ("second",)
