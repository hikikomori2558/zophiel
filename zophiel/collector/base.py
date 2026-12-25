"""Общие типы коллектора."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional


@dataclass
class FetchedItem:
    guid: str                 # глобально уникальный: url_norm или source-специфичный id
    url_norm: str
    title: str
    body: str
    published_at: Optional[str] = None   # ISO 8601 UTC
    raw_extra: Dict = field(default_factory=dict)


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def struct_to_iso(ts) -> Optional[str]:
    """time.struct_time (UTC, из feedparser) -> ISO 8601."""
    if not ts:
        return None
    return datetime.fromtimestamp(calendar.timegm(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_normalize(value: str) -> Optional[str]:
    """Приводит дату из внешних API к 'YYYY-MM-DDTHH:MM:SSZ' (python 3.9-safe)."""
    if not value:
        return None
    v = value.strip().replace("+00:00", "Z")
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
