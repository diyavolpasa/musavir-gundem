from __future__ import annotations

import json
import logging
import logging.handlers
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.security.redaction import redact_text

_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_source_code: ContextVar[str | None] = ContextVar("source_code", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = redact_text(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
            "run_id": _run_id.get(),
            "source": _source_code.get(),
        }
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class RedactingTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def configure_logging(logs_dir: Path, *, console: bool = True) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "musavir-gundem.jsonl"
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    file_handler = logging.handlers.RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=10,
        encoding="utf-8",
    )
    file_handler.setFormatter(JsonFormatter())
    root.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(
            RedactingTextFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        root.addHandler(console_handler)
    return log_path


def bind_run_context(run_id: str, source_code: str) -> tuple[Token[str | None], Token[str | None]]:
    return _run_id.set(run_id), _source_code.set(source_code)


def reset_run_context(tokens: tuple[Token[str | None], Token[str | None]]) -> None:
    _run_id.reset(tokens[0])
    _source_code.reset(tokens[1])

