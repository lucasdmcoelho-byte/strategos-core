"""Communication review data classes."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

class CommunicationError(ValueError):
    def __init__(self, code: str, path: str, detail: str) -> None:
        self.code = code
        self.path = path
        self.detail = detail
        super().__init__(f'{code} {path} {detail}')


@dataclass(frozen=True)
class ReviewItem:
    original: str
    status: str
    message: dict[str, object] | None = None
    code: str | None = None
    path: str | None = None
    detail: str | None = None
    effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Preview:
    items: tuple[ReviewItem, ...]
    base_version: int

    @property
    def valid(self) -> bool:
        return bool(self.items) and all(item.code is None for item in self.items)


@dataclass(frozen=True)
class Application:
    applied: bool
    items: tuple[ReviewItem, ...]


@dataclass
class _State:
    plans: dict[str, tuple[dict[str, object], dict[str, object], int, str]] = field(default_factory=dict)
    observations: dict[tuple[str, str], dict[str, object]] = field(default_factory=dict)
    events: dict[str, ReviewItem] = field(default_factory=dict)
    queries: dict[str, ReviewItem] = field(default_factory=dict)
    calculations: dict[str, dict[str, object]] = field(default_factory=dict)
    abc: dict[tuple[str, str | None, str], dict[str, object]] = field(default_factory=dict)
    priorities: dict[str, dict[str, object]] = field(default_factory=dict)
    orders: set[str] = field(default_factory=set)
    fills: dict[str, str] = field(default_factory=dict)
    receipts: dict[str, datetime] = field(default_factory=dict)
    version: int = 0

    @property
    def snapshot_id(self) -> str:
        return f'snapshot-{self.version}'
