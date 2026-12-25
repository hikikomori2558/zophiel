from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

import redis.asyncio as redis

from scraper_orchestration.transport.scripts import (
    CIRCUIT_BREAKER_RECORD_FAILURE_SCRIPT,
    CIRCUIT_BREAKER_REMAINING_SCRIPT,
)


@dataclass
class DomainCircuit:
    failures: int = 0
    opened_until: float = 0.0


class DomainCircuitBreaker(ABC):
    """Абстрактный circuit breaker для изоляции отказов по доменам."""

    def __init__(self, *, failure_threshold: int, cooldown_seconds: float) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds

    @abstractmethod
    async def allows(self, domain: str | None) -> bool:
        ...

    @abstractmethod
    async def cooldown_remaining_seconds(self, domain: str | None) -> float:
        ...

    @abstractmethod
    async def record_success(self, domain: str | None) -> None:
        ...

    @abstractmethod
    async def record_failure(self, domain: str | None) -> bool:
        """Возвращаю ``True``, если circuit только что открылся."""
        ...


class LocalDomainCircuitBreaker(DomainCircuitBreaker):
    """In-memory circuit breaker для однопроцессных tests."""

    def __init__(self, *, failure_threshold: int, cooldown_seconds: float) -> None:
        super().__init__(failure_threshold=failure_threshold, cooldown_seconds=cooldown_seconds)
        self._circuits: dict[str, DomainCircuit] = {}

    async def allows(self, domain: str | None) -> bool:
        if not domain:
            return True
        circuit = self._circuits.get(domain)
        if circuit is None:
            return True
        if circuit.opened_until <= time.time():
            circuit.opened_until = 0.0
            circuit.failures = 0
            return True
        return False

    async def cooldown_remaining_seconds(self, domain: str | None) -> float:
        if not domain:
            return 0.0
        circuit = self._circuits.get(domain)
        if circuit is None:
            return 0.0
        return max(0.0, circuit.opened_until - time.time())

    async def record_success(self, domain: str | None) -> None:
        if domain:
            self._circuits.pop(domain, None)

    async def record_failure(self, domain: str | None) -> bool:
        if not domain:
            return False
        circuit = self._circuits.setdefault(domain, DomainCircuit())
        now = time.time()
        if circuit.opened_until > now:
            return False
        if circuit.opened_until:
            circuit.failures = 0
            circuit.opened_until = 0.0
        circuit.failures += 1
        if circuit.failures >= self.failure_threshold:
            circuit.opened_until = now + self.cooldown_seconds
            return True
        return False


class RedisDomainCircuitBreaker(DomainCircuitBreaker):
    """Распределённый circuit breaker на Redis."""

    _MICROSECONDS_PER_SECOND = 1_000_000

    def __init__(
        self,
        *,
        redis_client: redis.Redis,
        failure_threshold: int,
        cooldown_seconds: float,
        key_prefix: str = "cb:domain",
    ) -> None:
        super().__init__(failure_threshold=failure_threshold, cooldown_seconds=cooldown_seconds)
        self._redis = redis_client
        self._key_prefix = key_prefix

    def _opened_key(self, domain: str) -> str:
        return f"{self._key_prefix}:{domain}:opened_until"

    def _failures_key(self, domain: str) -> str:
        return f"{self._key_prefix}:{domain}:failures"

    async def allows(self, domain: str | None) -> bool:
        if not domain:
            return True
        return await self._remaining_microseconds(domain) == 0

    async def cooldown_remaining_seconds(self, domain: str | None) -> float:
        if not domain:
            return 0.0
        remaining = await self._remaining_microseconds(domain)
        return remaining / self._MICROSECONDS_PER_SECOND

    async def record_success(self, domain: str | None) -> None:
        if not domain:
            return
        pipe = self._redis.pipeline()
        pipe.delete(self._failures_key(domain))
        pipe.delete(self._opened_key(domain))
        await pipe.execute()

    async def record_failure(self, domain: str | None) -> bool:
        if not domain:
            return False
        ttl = math.ceil(self.cooldown_seconds) + 60
        cooldown_microseconds = max(
            1,
            math.ceil(self.cooldown_seconds * self._MICROSECONDS_PER_SECOND),
        )
        result = await self._redis.eval(
            CIRCUIT_BREAKER_RECORD_FAILURE_SCRIPT,
            2,
            self._failures_key(domain),
            self._opened_key(domain),
            self.failure_threshold,
            ttl,
            cooldown_microseconds,
            ttl,
        )
        return bool(result)

    async def _remaining_microseconds(self, domain: str) -> int:
        result = await self._redis.eval(
            CIRCUIT_BREAKER_REMAINING_SCRIPT,
            2,
            self._failures_key(domain),
            self._opened_key(domain),
        )
        return max(0, int(result))
