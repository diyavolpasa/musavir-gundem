from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "***MASKELENDİ***"

_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
    re.compile(
        r"(?i)((?:api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|"
        r"password|passwd|smtp[_-]?password)\s*[:=]\s*)[^\s,;]+"
    ),
    re.compile(r"(?i)([?&](?:key|token|access_token|code)=)[^&\s]+"),
)

_SENSITIVE_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "client_secret",
    "access_token",
    "refresh_token",
    "password",
    "passwd",
    "smtp_password",
}


def redact_text(value: str) -> str:
    result = value
    for pattern in _PATTERNS:
        result = pattern.sub(lambda match: f"{match.group(1)}{REDACTED}", result)
    return result


def redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if str(key).lower() in _SENSITIVE_KEYS else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value

