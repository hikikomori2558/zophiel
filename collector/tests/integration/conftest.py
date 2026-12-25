from __future__ import annotations

import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import redis.asyncio as redis

from scraper_orchestration.transport.redis_streams import RedisStreamsBroker


APPROVAL_SIGNING_KEY = "integration-approval-key-with-more-than-32-bytes"


@pytest.fixture
async def redis_client() -> AsyncIterator[redis.Redis]:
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


@pytest.fixture
async def broker(redis_client: redis.Redis) -> AsyncIterator[RedisStreamsBroker]:
    prefix = f"test:{uuid4().hex}"
    broker = RedisStreamsBroker(
        redis_url=os.getenv("INTEGRATION_REDIS_URL", "redis://localhost:6380/15"),
        task_stream=f"{prefix}:tasks",
        group_name=f"{prefix}:workers",
        consumer_name="consumer-a",
        dlq_stream=f"{prefix}:dlq",
        failed_stream=f"{prefix}:failed",
        malformed_stream=f"{prefix}:malformed",
        audit_stream=f"{prefix}:audit",
        frontier_zset=f"{prefix}:frontier",
        expired_stream=f"{prefix}:expired",
        retry_zset=f"{prefix}:retry",
        access_challenge_stream=f"{prefix}:access-challenges",
        approval_signing_key=APPROVAL_SIGNING_KEY,
    )
    await broker.connect()
    try:
        yield broker
    finally:
        await broker.close()
