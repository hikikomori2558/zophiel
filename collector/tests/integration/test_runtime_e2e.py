from __future__ import annotations

import asyncio

import pytest

from scraper_orchestration.storage.artifacts import LocalArtifactStore
from scraper_orchestration.core.contracts import ScrapedRecord, ScrapeTask
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker
from scraper_orchestration.resilience.retry import RetryPolicy
from scraper_orchestration.worker.runtime import WorkerRuntime, WorkerRuntimeConfig
from scraper_orchestration.worker import BaseScraperWorker

pytestmark = pytest.mark.integration


class MemoryOutputQueue:
    def __init__(self) -> None:
        self.records: list[ScrapedRecord] = []

    async def publish(self, record: ScrapedRecord) -> int:
        self.records.append(record)
        return len(self.records)


class FakeScraperWorker(BaseScraperWorker[ScrapedRecord]):
    async def scrape(self, task: ScrapeTask) -> ScrapedRecord:
        return ScrapedRecord(
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            project_id=task.project_id,
            campaign_id=task.campaign_id,
            source_url=task.target_url,
            data={"ok": True},
        )


class SlowScraperWorker(BaseScraperWorker[ScrapedRecord]):
    async def scrape(self, task: ScrapeTask) -> ScrapedRecord:
        await asyncio.sleep(10)
        return ScrapedRecord(
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            project_id=task.project_id,
            campaign_id=task.campaign_id,
            source_url=task.target_url,
            data={"ok": True},
        )


async def test_worker_runtime_processes_task_end_to_end(
    broker: RedisStreamsBroker,
) -> None:
    output_queue = MemoryOutputQueue()
    worker = FakeScraperWorker(
        "company_profile",
        output_queue,  # type: ignore[arg-type]
        result_model=ScrapedRecord,
        max_retries=0,
    )
    runtime = WorkerRuntime(
        worker=worker,
        broker=broker,
        retry_policy=RetryPolicy(max_attempts=1, base_delay_seconds=1, max_delay_seconds=1),
        config=WorkerRuntimeConfig(
            concurrency=1,
            poll_timeout_ms=10,
            heartbeat_interval_seconds=1,
            require_proxy_ready=False,
        ),
    )
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)

    runtime_task = asyncio.create_task(runtime.run_forever())
    for _ in range(100):
        if output_queue.records:
            break
        await asyncio.sleep(0.05)
    await runtime.stop()
    await runtime_task
    await broker.connect()

    assert len(output_queue.records) == 1
    assert output_queue.records[0].task_id == task.task_id
    assert await broker.domain_pending_count("example.com") == 0
    assert worker.metrics.total_scraped == 1


async def test_worker_runtime_times_out_stuck_task(
    broker: RedisStreamsBroker,
    tmp_path,
) -> None:
    output_queue = MemoryOutputQueue()
    worker = SlowScraperWorker(
        "company_profile",
        output_queue,  # type: ignore[arg-type]
        result_model=ScrapedRecord,
        max_retries=0,
    )
    runtime = WorkerRuntime(
        worker=worker,
        broker=broker,
        retry_policy=RetryPolicy(max_attempts=0, base_delay_seconds=1, max_delay_seconds=1),
        config=WorkerRuntimeConfig(
            concurrency=1,
            poll_timeout_ms=10,
            heartbeat_interval_seconds=1,
            task_timeout_seconds=0.05,
            require_proxy_ready=False,
        ),
        artifact_store=LocalArtifactStore(root_path=str(tmp_path)),
    )
    task = ScrapeTask(
        target_url="https://example.com/slow",
        parser_type="company_profile",
        max_attempts=0,
    )
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)

    runtime_task = asyncio.create_task(runtime.run_forever())
    dlq_entries = []
    for _ in range(100):
        dlq_entries = await broker.read_dlq(count=10)
        if dlq_entries:
            break
        await asyncio.sleep(0.05)
    await runtime.stop()
    await runtime_task
    await broker.connect()

    assert len(output_queue.records) == 0
    assert dlq_entries
    assert dlq_entries[0].failure.error_type == "TaskExecutionTimeoutError"
    assert dlq_entries[0].failure.artifacts
    assert dlq_entries[0].failure.artifacts[0].kind == "failure_report"
    assert worker.metrics.failed_attempts == 1
    assert await broker.domain_pending_count("example.com") == 0
