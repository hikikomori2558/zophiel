from __future__ import annotations

import uvicorn

from scraper_orchestration.api.app import create_app
from scraper_orchestration.config import get_settings
from scraper_orchestration.observability.logging import configure_logging
from scraper_orchestration.observability.tracing import configure_tracing


def main() -> None:
    configure_logging()
    settings = get_settings()
    configure_tracing(
        enabled=settings.otel_enabled,
        service_name=f"{settings.otel_service_name}-api",
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
    )
    uvicorn.run(create_app(settings), host=settings.api_host, port=settings.api_port)


if __name__ == "__main__":
    main()
