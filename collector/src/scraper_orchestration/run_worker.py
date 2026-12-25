from __future__ import annotations

import asyncio
import os
import signal

from scraper_orchestration.config import get_settings
from scraper_orchestration.observability.logging import configure_logging
from scraper_orchestration.observability.tracing import configure_tracing
from scraper_orchestration.worker.factory import WorkerRuntimeFactory
from scraper_orchestration.worker.health import WorkerHealthServer


async def main() -> None:
    configure_logging(os.getenv("LOG_LEVEL", "INFO"))
    settings = get_settings()
    configure_tracing(
        enabled=settings.otel_enabled,
        service_name=f"{settings.otel_service_name}-worker",
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
    )

    runtime, queue = await WorkerRuntimeFactory.from_settings_async(
        settings,
        consumer_name=settings.redis_consumer_name or os.getenv("HOSTNAME") or "worker",
    )

    health_server = None
    if settings.worker_health_server_enabled:
        health_server = WorkerHealthServer(
            state=runtime.health_state,
            host=settings.worker_health_host,
            port=settings.worker_health_port,
        )

    demo_url = os.getenv("DEMO_TARGET_URL")
    if demo_url:
        from scraper_orchestration.core.contracts import ScrapeTask

        await runtime.broker.enqueue_task(
            ScrapeTask(
                target_url=demo_url,
                parser_type=settings.parser_type,
                correlation_id="demo",
                max_attempts=settings.task_max_attempts,
            ),
            dedupe_ttl_seconds=settings.task_dedupe_ttl_seconds,
        )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(runtime.stop()))

    try:
        if health_server is not None:
            await health_server.start()
        await runtime.run_forever()
    finally:
        if health_server is not None:
            await health_server.stop()
        await queue.close()


if __name__ == "__main__":
    asyncio.run(main())
