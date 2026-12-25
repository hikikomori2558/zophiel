from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class RetryDecision:
    should_retry: bool
    delay_seconds: float = 0.0


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: float = 5.0
    max_delay_seconds: float = 300.0
    jitter: bool = True

    def decide(self, *, attempt: int, retryable: bool) -> RetryDecision:
        if not retryable or attempt >= self.max_attempts:
            return RetryDecision(False)
        exponent = max(attempt - 1, 0)
        raw_delay = min(self.max_delay_seconds, self.base_delay_seconds * (2**exponent))
        delay = raw_delay
        if self.jitter:
            delay = random.uniform(0, raw_delay)
        return RetryDecision(True, delay)
