from __future__ import annotations

import pytest

from scraper_orchestration.core.contracts import ScrapedRecord
from scraper_orchestration.transport.redis_queue import RedisOutputQueue


def test_result_dedupe_key_uses_task_id_from_dict() -> None:
    first = RedisOutputQueue._result_dedupe_key({"task_id": "task-1"})
    second = RedisOutputQueue._result_dedupe_key({"task_id": "task-1"})

    assert first == second
    assert first is not None
    assert first.startswith("scraper:result:published:v2:")
    assert "task-1" not in first


def test_result_dedupe_key_is_absent_without_task_id() -> None:
    assert RedisOutputQueue._result_dedupe_key({"value": 1}) is None


def test_result_dedupe_is_tenant_and_observation_scoped() -> None:
    def record(*, tenant_id: str, tool_revision: str) -> ScrapedRecord:
        return ScrapedRecord(
            task_id="caller-controlled-task-id",
            parser_type="native_jsonl",
            tenant_id=tenant_id,
            source_url="https://example.test/source",
            data={"native": "unchanged"},
            source_schema="native-jsonl-v1",
            tool_revision=tool_revision,
        )

    first = RedisOutputQueue._result_dedupe_key(
        record(tenant_id="tenant-a", tool_revision="revision-a")
    )
    other_tenant = RedisOutputQueue._result_dedupe_key(
        record(tenant_id="tenant-b", tool_revision="revision-a")
    )
    other_observation = RedisOutputQueue._result_dedupe_key(
        record(tenant_id="tenant-a", tool_revision="revision-b")
    )

    assert len({first, other_tenant, other_observation}) == 3


@pytest.mark.asyncio
async def test_stream_publish_applies_configured_maxlen() -> None:
    calls: list[tuple[str, dict, dict]] = []

    class FakeRedis:
        async def xadd(self, stream: str, fields: dict, **options):
            calls.append((stream, fields, options))
            return "1-0"

    queue = RedisOutputQueue(
        "redis://unused",
        "scraped:validated",
        result_dedupe_ttl_seconds=None,
        stream_maxlen=1234,
    )
    queue._client = FakeRedis()  # type: ignore[assignment]

    assert await queue.publish({"value": 1}) == "1-0"
    assert calls[0][0] == "scraped:validated"
    assert calls[0][2] == {"maxlen": 1234, "approximate": True}
