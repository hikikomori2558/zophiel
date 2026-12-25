from __future__ import annotations

import asyncio
from collections.abc import Iterable
from copy import deepcopy

import structlog

from scraper_orchestration.core.contracts import ProxyReadiness, WorkerMetrics, WorkerStatus
from scraper_orchestration.notifier import LogNotifier, Notifier
from scraper_orchestration.proxy.client import ProxyCoreClient
from scraper_orchestration.restart import RestartBackend
from scraper_orchestration.worker.base import BaseScraperWorker


class ScraperSupervisor:
    """Асинхронно управляю жизненным циклом workers парсеров."""

    def __init__(
        self,
        *,
        workers: Iterable[BaseScraperWorker],
        proxy_client: ProxyCoreClient,
        restart_backend: RestartBackend | None = None,
        notifier: Notifier | None = None,
        poll_interval_seconds: float = 10.0,
        max_session_errors: int = 5,
        min_proxy_active: int = 10,
        min_proxy_connect_capable: int = 5,
        min_proxy_success_rate: float = 0.60,
        max_proxy_consecutive_failures: int = 10,
    ) -> None:
        self.workers = {worker.parser_type: worker for worker in workers}
        self.proxy_client = proxy_client
        self.restart_backend = restart_backend
        self.notifier = notifier or LogNotifier()
        self.poll_interval_seconds = poll_interval_seconds
        self.max_session_errors = max_session_errors
        self.min_proxy_active = min_proxy_active
        self.min_proxy_connect_capable = min_proxy_connect_capable
        self.min_proxy_success_rate = min_proxy_success_rate
        self.max_proxy_consecutive_failures = max_proxy_consecutive_failures
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._proxy_readiness: ProxyReadiness | None = None
        self._proxy_blocked_parser_types: set[str] = set()
        self.log = structlog.get_logger(self.__class__.__name__)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self.run_forever(), name="scraper-supervisor")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            await self._task

    async def run_forever(self) -> None:
        self.log.info("supervisor_started", worker_count=len(self.workers))
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except Exception as exc:
                self.log.exception("supervisor_tick_failed", error=str(exc))
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass
        self.log.info("supervisor_stopped")

    async def tick(self) -> None:
        self._proxy_readiness = await self.proxy_client.readiness()
        await self._apply_proxy_gate(self._proxy_readiness)
        await self._self_heal_workers()

    def stats(self) -> dict[str, WorkerMetrics]:
        return {
            parser_type: deepcopy(worker.metrics)
            for parser_type, worker in self.workers.items()
        }

    def proxy_readiness(self) -> ProxyReadiness | None:
        return deepcopy(self._proxy_readiness)

    async def _apply_proxy_gate(self, readiness: ProxyReadiness) -> None:
        degraded = (
            not readiness.ok
            or readiness.active < self.min_proxy_active
            or readiness.connect_capable < self.min_proxy_connect_capable
            or (
                readiness.success_rate is not None
                and readiness.success_rate < self.min_proxy_success_rate
            )
            or readiness.consecutive_failures >= self.max_proxy_consecutive_failures
        )
        if not degraded:
            for parser_type in self._proxy_blocked_parser_types:
                worker = self.workers.get(parser_type)
                if (
                    worker is not None
                    and worker.metrics.current_status == WorkerStatus.BLOCKED_BY_ANTIBOT
                ):
                    worker.metrics.current_status = WorkerStatus.IDLE
            self._proxy_blocked_parser_types.clear()
            return

        self.log.warning(
            "proxy_core_degraded",
            ok=readiness.ok,
            active=readiness.active,
            connect_capable=readiness.connect_capable,
            success_rate=readiness.success_rate,
            consecutive_failures=readiness.consecutive_failures,
        )
        for worker in self.workers.values():
            if worker.metrics.current_status == WorkerStatus.IDLE:
                worker.metrics.current_status = WorkerStatus.BLOCKED_BY_ANTIBOT
                self._proxy_blocked_parser_types.add(worker.parser_type)

    async def _self_heal_workers(self) -> None:
        for parser_type, worker in self.workers.items():
            metrics = worker.metrics
            if metrics.consecutive_session_errors < self.max_session_errors:
                continue

            self.log.warning(
                "worker_self_healing_triggered",
                parser_type=parser_type,
                consecutive_session_errors=metrics.consecutive_session_errors,
            )
            if self.restart_backend is not None:
                await self.restart_backend.restart(parser_type)
            metrics.current_status = WorkerStatus.IDLE
            metrics.consecutive_session_errors = 0
            await self.notifier.send(
                "Scraper worker restarted after consecutive session errors.",
                parser_type=parser_type,
                threshold=self.max_session_errors,
            )
