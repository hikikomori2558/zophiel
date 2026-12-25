from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker

pytestmark = pytest.mark.integration
UTC = timezone.utc


async def test_frontier_pumps_higher_priority_first(broker: RedisStreamsBroker) -> None:
    low_priority = ScrapeTask(
        target_url="https://example.com/low",
        parser_type="company_profile",
        priority=100,
    )
    high_priority = ScrapeTask(
        target_url="https://example.com/high",
        parser_type="company_profile",
        priority=1,
    )

    await broker.enqueue_frontier_task(low_priority, dedupe_ttl_seconds=60)
    await broker.enqueue_frontier_task(high_priority, dedupe_ttl_seconds=60)

    assert await broker.domain_backlog_count("example.com") == 2
    result = await broker.pump_frontier(limit=1)
    message = await broker.read_task(block_ms=10)

    assert result == {"moved": 1, "expired": 0}
    assert message is not None
    assert str(message.task.target_url) == "https://example.com/high"
    assert await broker.domain_backlog_count("example.com") == 2


async def test_frontier_expires_tasks_past_deadline(broker: RedisStreamsBroker) -> None:
    expired = ScrapeTask(
        target_url="https://example.com/expired",
        parser_type="company_profile",
        deadline_at=datetime.now(UTC) - timedelta(seconds=1),
    )

    await broker.enqueue_frontier_task(expired, dedupe_ttl_seconds=60)
    assert await broker.domain_backlog_count("example.com") == 1
    result = await broker.pump_frontier(limit=1)

    assert result == {"moved": 0, "expired": 1}
    assert await broker.stream_length(broker.expired_stream) == 1
    assert await broker.stream_length(broker.task_stream) == 0
    assert await broker.domain_backlog_count("example.com") == 0
