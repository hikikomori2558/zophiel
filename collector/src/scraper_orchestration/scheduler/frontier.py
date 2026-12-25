from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone

import structlog

from scraper_orchestration.observability.tracing import task_span
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker
from scraper_orchestration.worker.health import WorkerHealthServer, WorkerHealthState

UTC = timezone.utc


@dataclass
class FrontierSchedulerHealth:
    healthy: bool = True
    last_pump_at: datetime | None = None
    last_pump_moved: int = 0
    last_pump_expired: int = 0
    stale_threshold_seconds: float = 120.0

    @property
    def is_stale(self) -> bool:
        if self.last_pump_at is None:
            return False
        age_seconds = (datetime.now(UTC) - self.last_pump_at).total_seconds()
        return age_seconds > self.stale_threshold_seconds


class FrontierScheduler:
    def __init__(
        self,
        *,
        broker: RedisStreamsBroker,
        poll_interval_seconds: float = 1.0,
        batch_size: int = 100,
        health_port: int | None = None,
        health_host: str = "0.0.0.0",
        stale_threshold_seconds: float = 120.0,
    ) -> None:
        self.broker = broker
        self.poll_interval_seconds = poll_interval_seconds
        self.batch_size = batch_size
        self.health_port = health_port
        self.health_host = health_host
        self._stop_event = asyncio.Event()
        self._health = FrontierSchedulerHealth(stale_threshold_seconds=stale_threshold_seconds)
        self._health_state = WorkerHealthState()
        self._health_server: WorkerHealthServer | None = None
        self.log = structlog.get_logger(self.__class__.__name__)

    async def run_forever(self) -> None:
        await self.broker.connect()
        if self.health_port is not None:
            self._health_server = WorkerHealthServer(
                state=self._health_state,
                host=self.health_host,
                port=self.health_port,
            )
            await self._health_server.start()
        self.log.info("frontier_scheduler_started")
        try:
            while not self._stop_event.is_set():
                try:
                    with task_span(
                        "scheduler.pump_frontier",
                        batch_size=self.batch_size,
                    ):
                        result = await self.broker.pump_frontier(limit=self.batch_size)
                    self._health.last_pump_at = datetime.now(UTC)
                    self._health.last_pump_moved = result["moved"]
                    self._health.last_pump_expired = result["expired"]
                    self._health.healthy = True
                    self._health_state.mark_healthy()
                    if result["moved"] or result["expired"]:
                        self.log.info("frontier_pumped", **result)
                except Exception as exc:
                    self._health.healthy = False
                    self._health_state.healthy = False
                    self._health_state.reason = str(exc)
                    self.log.error("frontier_pump_failed", error=str(exc))
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self.poll_interval_seconds,
                    )
        finally:
            if self._health_server is not None:
                await self._health_server.stop()
            await self.broker.close()
            self.log.info("frontier_scheduler_stopped")

    async def stop(self) -> None:
        self._stop_event.set()
