from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Generic, TypeVar

import structlog
from pydantic import ValidationError

from scraper_orchestration.core.contracts import (
    ScrapeTask,
    ScrapedRecord,
    WorkerMetrics,
    WorkerStatus,
)
from scraper_orchestration.core.exceptions import (
    AntibotBlockedError,
    OutputPublishError,
    SessionDisconnectedError,
    ValidationScraperError,
)
from scraper_orchestration.storage.artifacts import ArtifactPayload, ArtifactStoreBackend
from scraper_orchestration.transport.redis_queue import RedisOutputQueue

ResultT = TypeVar("ResultT", bound=ScrapedRecord)


class BaseScraperWorker(ABC, Generic[ResultT]):
    """Базовый worker парсера со строгими контрактами и доставкой в Redis."""

    result_model: type[ResultT]

    def __init__(
        self,
        parser_type: str,
        output_queue: RedisOutputQueue,
        *,
        result_model: type[ResultT],
        max_retries: int = 2,
        artifact_store: ArtifactStoreBackend | None = None,
    ) -> None:
        self.parser_type = parser_type
        self.output_queue = output_queue
        self.result_model = result_model
        self.max_retries = max_retries
        self.artifact_store = artifact_store
        self.metrics = WorkerMetrics(parser_type=parser_type)
        self.log = structlog.get_logger(self.__class__.__name__).bind(parser_type=parser_type)

    async def run(self, task: ScrapeTask) -> ResultT:
        if task.parser_type != self.parser_type:
            raise ValueError(
                f"Task parser_type={task.parser_type!r} does not match worker "
                f"parser_type={self.parser_type!r}."
            )

        self.metrics.current_status = WorkerStatus.RUNNING
        start = time.perf_counter()
        self.log.info("scrape_started", task_id=task.task_id, target_url=str(task.target_url))

        try:
            result = await self._run_with_retries(task)
            try:
                validated = self.result_model.model_validate(result)
            except ValidationError as exc:
                raise ValidationScraperError(str(exc)) from exc
            try:
                await self.output_queue.publish(validated)
            except Exception as exc:
                raise OutputPublishError(str(exc)) from exc
            elapsed = time.perf_counter() - start
            self.metrics.total_scraped += 1
            self.metrics.consecutive_session_errors = 0
            self.metrics.current_status = WorkerStatus.IDLE
            self.metrics.last_error = None
            self.metrics.last_run_seconds = elapsed
            self.log.info(
                "scrape_succeeded",
                task_id=task.task_id,
                elapsed_seconds=round(elapsed, 4),
            )
            return validated
        except AntibotBlockedError as exc:
            self._record_failure(exc, WorkerStatus.BLOCKED_BY_ANTIBOT, start)
            raise
        except SessionDisconnectedError as exc:
            self.metrics.consecutive_session_errors += 1
            self._record_failure(exc, WorkerStatus.CRASHED, start)
            raise
        except asyncio.CancelledError as exc:
            self._record_failure(exc, WorkerStatus.CRASHED, start)
            raise
        except Exception as exc:
            self._record_failure(exc, WorkerStatus.CRASHED, start)
            raise

    async def _run_with_retries(self, task: ScrapeTask) -> ResultT:
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            try:
                return await self.scrape(task)
            except AntibotBlockedError:
                raise
            except SessionDisconnectedError as exc:
                last_error = exc
                if attempt > self.max_retries:
                    raise
                self.log.warning(
                    "scrape_session_retry",
                    task_id=task.task_id,
                    attempt=attempt,
                    error=str(exc),
                )
            except Exception:
                raise

        raise RuntimeError("unreachable retry state") from last_error

    def _record_failure(self, exc: Exception, status: WorkerStatus, start: float) -> None:
        elapsed = time.perf_counter() - start
        self.metrics.failed_attempts += 1
        self.metrics.current_status = status
        self.metrics.last_error = str(exc)
        self.metrics.last_run_seconds = elapsed
        self.log.error(
            "scrape_failed",
            status=status.value,
            elapsed_seconds=round(elapsed, 4),
            error=str(exc),
        )

    @abstractmethod
    async def scrape(self, task: ScrapeTask) -> ResultT:
        """Извлекаю данные и возвращаю экземпляр, совместимый с ``result_model``."""

    async def collect_failure_artifacts(
        self,
        task: ScrapeTask,
        exc: Exception,
    ) -> list[ArtifactPayload]:
        return []
