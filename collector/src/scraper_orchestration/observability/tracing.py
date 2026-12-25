from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_configured = False


def configure_tracing(
    *,
    enabled: bool,
    service_name: str,
    otlp_endpoint: str | None = None,
) -> None:
    global _configured
    if not enabled:
        return
    if _configured:
        return
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    exporter = (
        OTLPSpanExporter(endpoint=otlp_endpoint)
        if otlp_endpoint
        else OTLPSpanExporter()
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _configured = True


def get_tracer():
    return trace.get_tracer("scraper_orchestration")


@contextmanager
def task_span(name: str, **attributes: object) -> Iterator[None]:
    tracer = get_tracer()
    with tracer.start_as_current_span(name) as span:
        for key, value in attributes.items():
            if value is not None:
                span.set_attribute(key, value)
        yield
