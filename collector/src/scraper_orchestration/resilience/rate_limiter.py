from __future__ import annotations

import redis.asyncio as redis

from scraper_orchestration.transport.scripts import DOMAIN_RATE_LIMIT_SCRIPT


class DomainRateLimiter:
    """Token-bucket rate limiter для каждого домена на Redis.

    Он корректно работает при любом числе replicas: состояние token bucket
    находится в Redis, а проверка и расход выполняются атомарно одним Lua script.
    """

    def __init__(
        self,
        *,
        redis_client: redis.Redis,
        default_rps: float = 2.0,
        default_burst: float = 5.0,
        domain_overrides: dict[str, float] | None = None,
        key_prefix: str = "rl:domain",
    ) -> None:
        self._redis = redis_client
        self.default_rps = default_rps
        self.default_burst = default_burst
        self.domain_overrides = domain_overrides or {}
        self._key_prefix = key_prefix

    async def allows(self, domain: str | None) -> bool:
        if not domain:
            return True
        rps = self.domain_overrides.get(domain, self.default_rps)
        burst = self.domain_overrides.get(f"{domain}:burst", self.default_burst)
        result = await self._redis.eval(
            DOMAIN_RATE_LIMIT_SCRIPT,
            1,
            f"{self._key_prefix}:{domain}",
            burst,
            rps,
            1,  # стоимость одного запроса
        )
        return bool(result)
