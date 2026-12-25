from __future__ import annotations

from scraper_orchestration.resilience.retry import RetryPolicy


def test_retry_policy_retries_retryable_before_max_attempts() -> None:
    policy = RetryPolicy(max_attempts=3, base_delay_seconds=5, max_delay_seconds=60, jitter=False)

    decision = policy.decide(attempt=1, retryable=True)

    assert decision.should_retry is True
    assert decision.delay_seconds == 5


def test_retry_policy_stops_at_max_attempts() -> None:
    policy = RetryPolicy(max_attempts=3, base_delay_seconds=5, max_delay_seconds=60)

    decision = policy.decide(attempt=3, retryable=True)

    assert decision.should_retry is False


def test_retry_policy_does_not_retry_non_retryable_errors() -> None:
    policy = RetryPolicy(max_attempts=3, base_delay_seconds=5, max_delay_seconds=60)

    decision = policy.decide(attempt=1, retryable=False)

    assert decision.should_retry is False

