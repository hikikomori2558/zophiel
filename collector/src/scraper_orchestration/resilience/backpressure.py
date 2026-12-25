from __future__ import annotations

import asyncio

import structlog

from scraper_orchestration.transport.redis_streams import RedisStreamsBroker


class WorkerBackpressureSignal:
    """Worker читает сигналы здоровья системы и меняет скорость потребления.

    Когда DLQ разрастается, worker добровольно замедляется и даёт системе время
    восстановиться без вмешательства оператора.
    """

    def __init__(
        self,
        broker: RedisStreamsBroker,
        *,
        dlq_stream: str = "scraper:dlq",
        dlq_high_threshold: int = 10_000,
        dlq_medium_threshold: int = 1_000,
    ) -> None:
        self._broker = broker
        self._dlq_stream = dlq_stream
        self._dlq_high_threshold = dlq_high_threshold
        self._dlq_medium_threshold = dlq_medium_threshold
        self._slowdown_factor: float = 1.0
        self.log = structlog.get_logger(self.__class__.__name__)

    async def measure(self) -> float:
        """Возвращаю множитель задержки: 1.0 — норма, >1.0 — замедление."""
        try:
            dlq_len = await self._broker.stream_length(self._dlq_stream)
        except Exception:
            return self._slowdown_factor

        if dlq_len > self._dlq_high_threshold:
            self._slowdown_factor = 3.0
        elif dlq_len > self._dlq_medium_threshold:
            self._slowdown_factor = 1.5
        else:
            self._slowdown_factor = 1.0

        if self._slowdown_factor > 1.0:
            self.log.warning(
                "backpressure_activated",
                dlq_length=dlq_len,
                slowdown_factor=self._slowdown_factor,
            )
        return self._slowdown_factor

    async def sleep_if_needed(self) -> None:
        factor = await self.measure()
        if factor > 1.0:
            await asyncio.sleep(0.1 * factor)
