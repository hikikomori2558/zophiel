from __future__ import annotations

import asyncio
import os
import signal

from scraper_orchestration.config import get_settings
from scraper_orchestration.observability.logging import configure_logging
from scraper_orchestration.observability.tracing import configure_tracing
from scraper_orchestration.scheduler.frontier import FrontierScheduler
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker


async def main() -> None:
    configure_logging(os.getenv("LOG_LEVEL", "INFO"))
    settings = get_settings()
    configure_tracing(
        enabled=settings.otel_enabled,
        service_name=f"{settings.otel_service_name}-scheduler",
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
    )
    broker = RedisStreamsBroker(
        redis_url=settings.redis_url,
        task_stream=settings.redis_task_stream,
        group_name=settings.redis_consumer_group,
        consumer_name="frontier-scheduler",
        dlq_stream=settings.redis_dlq_stream,
        failed_stream=settings.redis_failed_stream,
        malformed_stream=settings.redis_malformed_stream,
        audit_stream=settings.redis_audit_stream,
        frontier_zset=settings.redis_frontier_zset,
        expired_stream=settings.redis_expired_stream,
        retry_zset=settings.redis_retry_zset,
        access_challenge_stream=settings.redis_access_challenge_stream,
        route_tasks_by_parser=True,
        proxy_feedback_stream=settings.redis_proxy_feedback_stream,
        stream_maxlen=settings.redis_stream_maxlen,
        dlq_maxlen=settings.redis_dlq_maxlen,
        failed_maxlen=settings.redis_failed_maxlen,
        audit_maxlen=settings.redis_audit_maxlen,
        malformed_maxlen=settings.redis_malformed_maxlen,
        access_challenge_maxlen=settings.redis_access_challenge_maxlen,
    )
    scheduler = FrontierScheduler(
        broker=broker,
        poll_interval_seconds=settings.scheduler_poll_interval_seconds,
        batch_size=settings.scheduler_batch_size,
        health_port=settings.worker_health_port if settings.worker_health_server_enabled else None,
        health_host=settings.worker_health_host,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(scheduler.stop()))
    await scheduler.run_forever()


if __name__ == "__main__":
    asyncio.run(main())
