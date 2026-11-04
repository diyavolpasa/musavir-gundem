from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import AuthSession, User

SESSION_COOKIE = "musavir_session"
SESSION_LIFETIME = timedelta(hours=12)
PASSWORD_MIN_LENGTH = 8
_USERNAME_PATTERN = re.compile(r"^[\w.@+-]{3,64}$", re.UNICODE)
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


class UserInputError(ValueError):
    """Raised when a user account request is invalid."""


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_username(username: str) -> str:
    return username.strip().casefold()


def validate_username(username: str) -> str:
    cleaned = username.strip()
    if not _USERNAME_PATTERN.fullmatch(cleaned):
        raise UserInputError(
            "Kullanıcı adı 3-64 karakter olmalı; harf, rakam, nokta, @, +, - ve _ içerebilir."
        )
    return cleaned


def validate_password(password: str) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise UserInputError(f"Şifre en az {PASSWORD_MIN_LENGTH} karakter olmalı.")
    if password.isspace():
        raise UserInputError("Şifre yalnızca boşluklardan oluşamaz.")


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return "$".join(
        (
            "scrypt",
            str(_SCRYPT_N),
            str(_SCRYPT_R),
            str(_SCRYPT_P),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(derived).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_value, expected_value = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_value.encode("ascii"))
        expected = base64.urlsafe_b64decode(expected_value.encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def create_user(
    session_factory: sessionmaker[Session],
    *,
    username: str,
    password: str,
    role: str,
    display_name: str | None = None,
) -> User:
    cleaned_username = validate_username(username)
    normalized = normalize_username(cleaned_username)
    if role not in {"admin", "viewer"}:
        raise UserInputError("Rol admin veya viewer olmalı.")
    cleaned_display_name = (display_name or cleaned_username).strip()
    if not cleaned_display_name or len(cleaned_display_name) > 120:
        raise UserInputError("Görünen ad 1-120 karakter olmalı.")
    password_hash = hash_password(password)

    with session_factory.begin() as session:
        existing = session.scalar(
            select(User).where(User.username_normalized == normalized)
        )
        if existing is not None:
            raise UserInputError("Bu kullanıcı adı zaten mevcut.")
        user = User(
            username=cleaned_username,
            username_normalized=normalized,
            display_name=cleaned_display_name,
            password_hash=password_hash,
            role=role,
            active=True,
        )
        session.add(user)
        session.flush()
        return user


def change_password(
    session_factory: sessionmaker[Session],
    *,
    username: str,
    password: str,
) -> None:
    password_hash = hash_password(password)
    normalized = normalize_username(username)
    with session_factory.begin() as session:
        user = session.scalar(select(User).where(User.username_normalized == normalized))
        if user is None:
            raise UserInputError("Kullanıcı bulunamadı.")
        user.password_hash = password_hash
        session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))


def create_auth_session(
    session_factory: sessionmaker[Session],
    *,
    user_id: int,
) -> tuple[str, AuthSession]:
    now = utc_now()
    raw_token = secrets.token_urlsafe(32)
    auth_session = AuthSession(
        user_id=user_id,
        token_hash=hash_session_token(raw_token),
        csrf_token=secrets.token_urlsafe(32),
        created_at=now,
        expires_at=now + SESSION_LIFETIME,
    )
    with session_factory.begin() as session:
        session.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
        session.add(auth_session)
        session.flush()
    return raw_token, auth_session


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def delete_auth_session(
    session_factory: sessionmaker[Session], raw_token: str | None
) -> None:
    if not raw_token:
        return
    with session_factory.begin() as session:
        session.execute(
            delete(AuthSession).where(AuthSession.token_hash == hash_session_token(raw_token))
        )
