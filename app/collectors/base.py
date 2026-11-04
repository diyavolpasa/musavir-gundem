from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class RawItem:
    url: str
    title: str
    published_at: datetime | None = None
    summary: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class BaseCollector(ABC):
    code: str

    @abstractmethod
    def fetch(self) -> list[RawItem]:
        """Collect source items without writing them to storage."""


class DemoCollector(BaseCollector):
    code = "demo"

    def fetch(self) -> list[RawItem]:
        return [
            RawItem(
                url="https://example.invalid/duyuru/1",
                title="Örnek kaynak bağlantısı başarıyla çalıştı",
                summary="Bu kayıt yalnızca altyapı doğrulaması içindir.",
            )
        ]

