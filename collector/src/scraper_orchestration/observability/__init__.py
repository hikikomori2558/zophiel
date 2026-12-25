"""Я объединяю логирование, метрики, трассировку и аудит."""

from __future__ import annotations

from scraper_orchestration.observability.audit import AuditEvent
from scraper_orchestration.observability.logging import configure_logging
from scraper_orchestration.observability.metrics import (
    PROXY_CORE_CONNECT_CAPABLE,
    PROXY_CORE_READY,
    REDIS_STREAM_LENGTH,
    TASKS_CONSUMED,
    TASKS_DEDUPED,
    TASKS_DLQ,
    TASKS_FAILED,
    TASKS_RECLAIMED,
    TASKS_RETRIED,
    TASKS_SUCCEEDED,
    TASK_DURATION,
    TASK_LEASE_REFRESHED,
    TASK_LEASE_REFRESH_FAILED,
    WORKER_STATUS,
)
from scraper_orchestration.observability.tracing import configure_tracing, task_span

__all__ = [
    "AuditEvent",
    "PROXY_CORE_CONNECT_CAPABLE",
    "PROXY_CORE_READY",
    "REDIS_STREAM_LENGTH",
    "TASKS_CONSUMED",
    "TASKS_DEDUPED",
    "TASKS_DLQ",
    "TASKS_FAILED",
    "TASKS_RECLAIMED",
    "TASKS_RETRIED",
    "TASKS_SUCCEEDED",
    "TASK_DURATION",
    "TASK_LEASE_REFRESHED",
    "TASK_LEASE_REFRESH_FAILED",
    "WORKER_STATUS",
    "configure_logging",
    "configure_tracing",
    "task_span",
]
