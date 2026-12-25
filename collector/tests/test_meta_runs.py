from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.meta_runs import (
    InvalidMetaRunTransition,
    MetaRunBudget,
    MetaRunPhase,
    MetaRunProvider,
    MetaRunState,
    deterministic_meta_run_idempotency_key,
    fingerprint_meta_run_request,
)
from scraper_orchestration.transport.meta_runs import (
    InMemoryMetaRunStore,
    MetaRunAlreadyExists,
    MetaRunIdempotencyConflict,
    MetaRunVersionConflict,
)


UTC = timezone.utc
NOW = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)
TARGET_SCOPE = "v1-" + "a" * 64


def _state(
    *,
    run_id: str = "run-1",
    task_id: str = "task-1",
    max_cost_usd: Decimal | None = Decimal("10.00"),
) -> MetaRunState:
    return MetaRunState.create(
        run_id=run_id,
        task_id=task_id,
        tenant_id="tenant-1",
        project_id="project-1",
        campaign_id="campaign-1",
        provider=MetaRunProvider.AXIOM,
        target_scope=TARGET_SCOPE,
        request_fingerprint=fingerprint_meta_run_request(
            {"target_scope": TARGET_SCOPE, "profile": "passive"}
        ),
        budget=MetaRunBudget(
            max_runtime_seconds=3_600,
            max_instances=4,
            max_cost_usd=max_cost_usd,
        ),
        now=NOW,
    )


def test_request_fingerprint_and_idempotency_key_are_deterministic() -> None:
    first_fingerprint = fingerprint_meta_run_request(
        {"profile": "passive", "modules": ["dns", "http"]}
    )
    second_fingerprint = fingerprint_meta_run_request(
        {"modules": ["dns", "http"], "profile": "passive"}
    )

    assert first_fingerprint == second_fingerprint
    first_key = deterministic_meta_run_idempotency_key(
        provider="axiom",
        tenant_id="tenant-1",
        task_id="task-1",
        target_scope=TARGET_SCOPE,
        request_fingerprint=first_fingerprint,
    )
    second_key = deterministic_meta_run_idempotency_key(
        provider=MetaRunProvider.AXIOM,
        tenant_id="tenant-1",
        task_id="task-1",
        target_scope=TARGET_SCOPE,
        request_fingerprint=second_fingerprint,
    )

    assert first_key == second_key
    assert first_key.startswith("meta-run:v1:")
    assert first_key != deterministic_meta_run_idempotency_key(
        provider="reconftw",
        tenant_id="tenant-1",
        task_id="task-1",
        target_scope=TARGET_SCOPE,
        request_fingerprint=first_fingerprint,
    )


def test_meta_run_state_has_no_arbitrary_secret_container() -> None:
    state = _state()
    persisted = state.model_dump(mode="json")

    assert state.remote_run_name.startswith("orch-axiom-")
    assert not any("token" in name or "secret" in name for name in persisted)

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        MetaRunState.model_validate({**persisted, "api_token": "must-not-be-persisted"})

    with pytest.raises(ValidationError, match="opaque non-credential identifier"):
        state.transition(
            MetaRunPhase.RUNNING,
            now=NOW + timedelta(seconds=1),
            provider_handle="https://user:secret@example.test/run?id=1",
        )


def test_valid_phase_sequence_increments_versions_and_preserves_identity() -> None:
    submitting = _state()
    running = submitting.transition(
        MetaRunPhase.RUNNING,
        now=NOW + timedelta(seconds=1),
        provider_handle="fleet/run-123",
        next_poll_at=NOW + timedelta(seconds=30),
    )
    polled = running.transition(
        MetaRunPhase.RUNNING,
        now=NOW + timedelta(seconds=30),
        next_poll_at=NOW + timedelta(seconds=60),
        poll_observed=True,
        consumed_cost_usd=Decimal("1.25"),
    )
    collecting = polled.transition(
        MetaRunPhase.COLLECTING,
        now=NOW + timedelta(seconds=61),
    )
    succeeded = collecting.transition(
        MetaRunPhase.SUCCEEDED,
        now=NOW + timedelta(seconds=62),
        consumed_cost_usd=Decimal("1.50"),
    )

    assert [
        submitting.state_version,
        running.state_version,
        polled.state_version,
        collecting.state_version,
        succeeded.state_version,
    ] == [1, 2, 3, 4, 5]
    assert running.started_at == NOW + timedelta(seconds=1)
    assert polled.poll_count == 1
    assert succeeded.is_terminal is True
    assert succeeded.next_poll_at is None
    assert succeeded.completed_at == NOW + timedelta(seconds=62)
    assert succeeded.idempotency_key == submitting.idempotency_key
    assert succeeded.provider_handle == "fleet/run-123"

    restored = MetaRunState.model_validate_json(succeeded.model_dump_json())
    assert restored == succeeded
    with pytest.raises(InvalidMetaRunTransition, match="not allowed"):
        succeeded.transition(MetaRunPhase.RUNNING, now=NOW + timedelta(seconds=63))


def test_invalid_transitions_deadlines_and_budget_are_rejected() -> None:
    state = _state(max_cost_usd=Decimal("2.00"))

    with pytest.raises(InvalidMetaRunTransition, match="not allowed"):
        state.transition(
            MetaRunPhase.SUCCEEDED,
            now=NOW + timedelta(seconds=1),
            provider_handle="run-123",
        )
    with pytest.raises(ValidationError, match="approved budget"):
        state.transition(
            MetaRunPhase.RUNNING,
            now=NOW + timedelta(seconds=1),
            provider_handle="run-123",
            consumed_cost_usd=Decimal("2.01"),
        )
    with pytest.raises(InvalidMetaRunTransition, match="deadline elapsed"):
        state.transition(
            MetaRunPhase.RUNNING,
            now=state.deadline_at,
            provider_handle="run-123",
        )

    expired = state.expire_if_due(now=state.deadline_at)
    assert expired.phase == MetaRunPhase.EXPIRED
    assert expired.is_terminal
    assert expired.state_version == 2

    with pytest.raises(ValidationError, match="max_runtime_seconds"):
        MetaRunState.create(
            run_id="run-too-long",
            task_id="task-too-long",
            tenant_id="tenant-1",
            provider="axiom",
            target_scope=TARGET_SCOPE,
            request_fingerprint="b" * 64,
            budget=MetaRunBudget(max_runtime_seconds=60),
            now=NOW,
            deadline_at=NOW + timedelta(seconds=61),
        )


def test_failed_state_accepts_only_a_bounded_non_secret_error_code() -> None:
    state = _state()

    with pytest.raises(ValidationError, match="FAILED requires"):
        state.transition(MetaRunPhase.FAILED, now=NOW + timedelta(seconds=1))

    failed = state.transition(
        MetaRunPhase.FAILED,
        now=NOW + timedelta(seconds=1),
        failure_code="provider_submit_failed",
    )
    assert failed.failure_code == "provider_submit_failed"
    assert "message" not in failed.model_dump()


@pytest.mark.asyncio
async def test_in_memory_store_enforces_create_idempotency_and_cas() -> None:
    store = InMemoryMetaRunStore()
    initial = _state()

    assert await store.create(initial) == initial
    assert await store.get(initial.run_id) == initial
    assert await store.get_by_idempotency_key(initial.idempotency_key) == initial

    with pytest.raises(MetaRunAlreadyExists):
        await store.create(initial)

    same_intent_new_run_id = _state(run_id="run-2")
    with pytest.raises(MetaRunIdempotencyConflict) as exc_info:
        await store.create(same_intent_new_run_id)
    assert exc_info.value.existing_run_id == initial.run_id

    running = initial.transition(
        MetaRunPhase.RUNNING,
        now=NOW + timedelta(seconds=1),
        provider_handle="run-remote-1",
        next_poll_at=NOW + timedelta(seconds=100),
        consumed_cost_usd=Decimal("1.00"),
    )
    assert await store.compare_and_set(running, expected_version=1) == running

    stale_replacement = initial.transition(
        MetaRunPhase.CANCELLED,
        now=NOW + timedelta(seconds=2),
    )
    with pytest.raises(MetaRunVersionConflict) as conflict:
        await store.compare_and_set(stale_replacement, expected_version=1)
    assert conflict.value.actual_version == 2


@pytest.mark.asyncio
async def test_in_memory_due_index_tracks_cas_state() -> None:
    store = InMemoryMetaRunStore()
    initial = _state()
    await store.create(initial)

    assert await store.list_due(now=NOW) == [initial]

    running = initial.transition(
        MetaRunPhase.RUNNING,
        now=NOW + timedelta(seconds=1),
        provider_handle="remote-1",
        next_poll_at=NOW + timedelta(seconds=100),
    )
    await store.compare_and_set(running, expected_version=1)
    assert await store.list_due(now=NOW + timedelta(seconds=99)) == []
    assert await store.list_due(now=NOW + timedelta(seconds=100)) == [running]

    collecting = running.transition(
        MetaRunPhase.COLLECTING,
        now=NOW + timedelta(seconds=101),
    )
    await store.compare_and_set(collecting, expected_version=2)
    assert await store.list_due(now=NOW + timedelta(seconds=102)) == []

    succeeded = collecting.transition(
        MetaRunPhase.SUCCEEDED,
        now=NOW + timedelta(seconds=103),
    )
    await store.compare_and_set(succeeded, expected_version=3)
    assert await store.list_due(now=succeeded.deadline_at) == []
