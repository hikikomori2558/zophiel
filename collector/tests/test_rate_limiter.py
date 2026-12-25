from __future__ import annotations

import asyncio
import os

import pytest
import redis.asyncio as redis

from scraper_orchestration.resilience.rate_limiter import DomainRateLimiter


@pytest.fixture
async def rl_redis_client() -> redis.Redis:
    redis_url = os.getenv("INTEGRATION_REDIS_URL", "redis://localhost:6380/15")
    client = redis.from_url(redis_url, decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        pytest.skip(f"Redis integration service is not available: {exc}")
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.mark.asyncio
async def test_rate_limiter_allows_burst(rl_redis_client: redis.Redis) -> None:
    limiter = DomainRateLimiter(
        redis_client=rl_redis_client,
        default_rps=2.0,
        default_burst=3.0,
    )
    results = [await limiter.allows("example.com") for _ in range(5)]
    assert results[:3] == [True, True, True]
    assert results[3] is False


@pytest.mark.asyncio
async def test_rate_limiter_refills_over_time(rl_redis_client: redis.Redis) -> None:
    limiter = DomainRateLimiter(
        redis_client=rl_redis_client,
        default_rps=10.0,
        default_burst=1.0,
    )
    assert await limiter.allows("example.com") is True
    assert await limiter.allows("example.com") is False
    await asyncio.sleep(0.15)  # 10 запросов/с → 1 токен каждые 0,1 с.
    assert await limiter.allows("example.com") is True


@pytest.mark.asyncio
async def test_rate_limiter_null_domain_always_allows(rl_redis_client: redis.Redis) -> None:
    limiter = DomainRateLimiter(
        redis_client=rl_redis_client,
        default_rps=0.1,
        default_burst=0.0,
    )
    assert await limiter.allows(None) is True


@pytest.mark.asyncio
async def test_rate_limiter_domain_isolation(rl_redis_client: redis.Redis) -> None:
    limiter = DomainRateLimiter(
        redis_client=rl_redis_client,
        default_rps=2.0,
        default_burst=1.0,
    )
    # Выжимаю лимит домена A.
    assert await limiter.allows("a.example.com") is True
    assert await limiter.allows("a.example.com") is False
    # Домен B должен остаться разрешённым.
    assert await limiter.allows("b.example.com") is True
