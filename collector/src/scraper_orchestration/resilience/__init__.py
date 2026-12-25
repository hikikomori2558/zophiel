"""Я собираю circuit breaker, admission, retry, rate limiter и backpressure."""

from __future__ import annotations

from scraper_orchestration.resilience.admission import (
    AdmissionController,
    AdmissionDecision,
    AdmissionSnapshot,
)
from scraper_orchestration.resilience.backpressure import WorkerBackpressureSignal
from scraper_orchestration.resilience.circuit_breaker import (
    DomainCircuitBreaker,
    RedisDomainCircuitBreaker,
)
from scraper_orchestration.resilience.rate_limiter import DomainRateLimiter
from scraper_orchestration.resilience.retry import RetryDecision, RetryPolicy

__all__ = [
    "AdmissionController",
    "AdmissionDecision",
    "AdmissionSnapshot",
    "DomainCircuitBreaker",
    "DomainRateLimiter",
    "RedisDomainCircuitBreaker",
    "RetryDecision",
    "RetryPolicy",
    "WorkerBackpressureSignal",
]
