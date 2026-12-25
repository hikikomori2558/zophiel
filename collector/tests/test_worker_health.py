from __future__ import annotations

from scraper_orchestration.worker.health import WorkerHealthState


def test_worker_health_state_flips_after_poison_threshold() -> None:
    state = WorkerHealthState()

    state.record_poison(threshold=3, reason="TaskExecutionTimeoutError")
    state.record_poison(threshold=3, reason="TaskExecutionTimeoutError")

    assert state.healthy is True
    assert state.consecutive_poisons == 2

    state.record_poison(threshold=3, reason="TaskExecutionTimeoutError")

    assert state.healthy is False
    assert state.reason == "TaskExecutionTimeoutError"


def test_worker_health_state_success_resets_poison_counter() -> None:
    state = WorkerHealthState()
    state.record_poison(threshold=3, reason="BrowserCrashError")

    state.mark_healthy()

    assert state.healthy is True
    assert state.reason is None
    assert state.consecutive_poisons == 0
