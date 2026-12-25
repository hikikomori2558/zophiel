"""Я оркестрирую получение данных первого слоя через парсеры и инструменты."""

from __future__ import annotations

from scraper_orchestration.core.contracts import (
    ScrapeTask,
    ScrapedRecord,
    TypedScrapedRecord,
    WorkerStatus,
)
from scraper_orchestration.worker.base import BaseScraperWorker
from scraper_orchestration.worker.runtime import WorkerRuntime
from scraper_orchestration.worker.supervisor import ScraperSupervisor

__all__ = [
    "BaseScraperWorker",
    "ScrapedRecord",
    "ScrapeTask",
    "ScraperSupervisor",
    "TypedScrapedRecord",
    "WorkerRuntime",
    "WorkerStatus",
]
