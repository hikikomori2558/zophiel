from __future__ import annotations

import os
from uuid import uuid4

import pytest
import redis.asyncio as redis

from scraper_orchestration.core.contracts import ScrapedRecord
from scraper_orchestration.transport.redis_queue import RedisOutputQueue


pytestmark = pytest.mark.integration


async def test_result_publish_is_atomic_and_observation_scoped(
    redis_client: redis.Redis,
) -> None:
    queue_name = f"test:{uuid4().hex}:validated"
    queue = RedisOutputQueue(
        redis_url=os.getenv("INTEGRATION_REDIS_URL", "redis://localhost:6380/15"),
        queue_name=queue_name,
        mode="streams",
        result_dedupe_ttl_seconds=60,
    )
    await queue.connect()
    try:
        common = {
            "task_id": "caller-task-id",
            "parser_type": "native_jsonl",
            "source_url": "https://example.test/source",
            "data": {"native": "unchanged"},
            "source_schema": "native-jsonl-v1",
        }
        first = ScrapedRecord(
            tenant_id="tenant-a",
            tool_revision="revision-a",
            **common,
        )
        duplicate = first.model_copy(deep=True)
        changed_revision = ScrapedRecord(
            tenant_id="tenant-a",
            tool_revision="revision-b",
            **common,
        )
        other_tenant = ScrapedRecord(
            tenant_id="tenant-b",
            tool_revision="revision-a",
            **common,
        )

        assert await queue.publish(first) != 0
        assert await queue.publish(duplicate) == 0
        assert await queue.publish(changed_revision) != 0
        assert await queue.publish(other_tenant) != 0

        entries = await redis_client.xrange(queue_name)
        assert len(entries) == 3
        assert all(set(fields) == {"payload", "observation"} for _, fields in entries)
    finally:
        await queue.close()
