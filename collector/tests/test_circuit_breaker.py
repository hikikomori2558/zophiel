from __future__ import annotations

import asyncio
import os

import pytest
import redis.asyncio as redis

from scraper_orchestration.resilience.circuit_breaker import (
    LocalDomainCircuitBreaker,
    RedisDomainCircuitBreaker,
)


@pytest.mark.asyncio
async def test_domain_circuit_opens_after_threshold() -> None:
    breaker = LocalDomainCircuitBreaker(failure_threshold=2, cooldown_seconds=60)

    assert await breaker.record_failure("example.com") is False
    assert await breaker.record_failure("example.com") is True
    assert await breaker.record_failure("example.com") is False
    assert await breaker.allows("example.com") is False


@pytest.mark.asyncio
async def test_domain_circuit_success_resets_failures() -> None:
    breaker = LocalDomainCircuitBreaker(failure_threshold=2, cooldown_seconds=60)

    await breaker.record_failure("example.com")
    await breaker.record_success("example.com")

    assert await breaker.allows("example.com") is True
    assert await breaker.record_failure("example.com") is False


# ---------------------------------------------------------------------------
# Интеграционные тесты Redis circuit breaker.
# ---------------------------------------------------------------------------


@pytest.fixture
async def redis_cb_client() -> redis.Redis:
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
async def test_redis_circuit_breaker_concurrent_failures(redis_cb_client: redis.Redis) -> None:
    """Гонка: несколько воркеров одновременно записывают сбои.

    Только один из них должен открыть circuit breaker.
    """
    breaker = RedisDomainCircuitBreaker(
        redis_client=redis_cb_client,
        failure_threshold=3,
        cooldown_seconds=60,
    )
    results = await asyncio.gather(*[
        breaker.record_failure("example.com") for _ in range(5)
    ])
    assert sum(results) == 1
    assert await breaker.allows("example.com") is False


@pytest.mark.asyncio
async def test_redis_circuit_breaker_expires_after_cooldown(redis_cb_client: redis.Redis) -> None:
    """После периода ожидания circuit breaker должен закрыться автоматически."""
    breaker = RedisDomainCircuitBreaker(
        redis_client=redis_cb_client,
        failure_threshold=3,
        cooldown_seconds=0.1,
    )
    for _ in range(3):
        await breaker.record_failure("example.com")
    assert await breaker.allows("example.com") is False
    await asyncio.sleep(0.2)
    assert await breaker.allows("example.com") is True


@pytest.mark.asyncio
async def test_redis_circuit_breaker_success_resets(redis_cb_client: redis.Redis) -> None:
    breaker = RedisDomainCircuitBreaker(
        redis_client=redis_cb_client,
        failure_threshold=3,
        cooldown_seconds=60,
    )
    await breaker.record_failure("example.com")
    await breaker.record_failure("example.com")
    await breaker.record_success("example.com")
    # После успешного сброса счётчик сбоев должен обнулиться.
    assert await breaker.allows("example.com") is True
