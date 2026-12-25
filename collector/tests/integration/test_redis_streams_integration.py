from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from scraper_orchestration.observability.audit import AuditEvent
from scraper_orchestration.core.approval import ApprovalSigner, approval_task_digest
from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ApprovalCapability,
    ApprovalLease,
    ApprovalLeaseState,
    ApprovalRequestState,
    OperatorApprovalRequest,
    ScrapeTask,
    TaskFailure,
)
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker

pytestmark = pytest.mark.integration
UTC = timezone.utc
APPROVAL_SIGNING_KEY = "integration-approval-key-with-more-than-32-bytes"


async def test_enqueue_uses_canonical_dedupe_and_domain_pending(
    broker: RedisStreamsBroker,
) -> None:
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")

    first_id = await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    duplicate_id = await broker.enqueue_task(task, dedupe_ttl_seconds=60)

    assert first_id is not None
    assert duplicate_id is None
    assert await broker.stream_length(broker.task_stream) == 1
    assert await broker.domain_pending_count("example.com") == 1


async def test_payload_target_controls_backlog_scope_without_raw_redis_key(
    broker: RedisStreamsBroker,
) -> None:
    task = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="bbot_scan",
        domain="forged.invalid",
        payload={"target": "actual.example.com"},
    )

    await broker.enqueue_task(task, dedupe_ttl_seconds=60)

    assert await broker.domain_pending_count("actual.example.com") == 1
    assert await broker.domain_pending_count("queue-label.invalid") == 0
    scope = task_guard_scope(task)
    assert scope is not None
    keys = await broker._require_client().keys("scraper:scope:*")
    assert any(scope in key for key in keys)
    assert all("actual.example.com" not in key for key in keys)


async def test_success_ack_removes_domain_pending(broker: RedisStreamsBroker) -> None:
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    message = await broker.read_task(block_ms=10)

    assert message is not None
    await broker.ack_task(message)

    assert await broker.domain_pending_count("example.com") == 0


async def test_retry_transition_is_atomic_enough_for_observable_state(
    broker: RedisStreamsBroker,
) -> None:
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    message = await broker.read_task(block_ms=10)
    assert message is not None
    failure = TaskFailure(
        task=message.task,
        error_type="SessionDisconnectedError",
        error_message="lost session",
        retryable=True,
        stream_message_id=message.stream_message_id,
    )

    await broker.schedule_retry(
        original_message_id=message.stream_message_id,
        task=message.task,
        delay_seconds=0,
        failure=failure,
    )

    assert await broker.stream_length(broker.failed_stream) == 1
    assert await broker.domain_pending_count("example.com") == 0
    assert await broker.pump_due_retries() == 1
    assert await broker.stream_length(broker.task_stream) == 2


async def test_defer_task_does_not_increment_attempt(broker: RedisStreamsBroker) -> None:
    task = ScrapeTask(
        target_url="https://example.com/a",
        parser_type="company_profile",
        attempt=2,
    )
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    message = await broker.read_task(block_ms=10)
    assert message is not None

    await broker.defer_task(
        original_message_id=message.stream_message_id,
        task=message.task,
        delay_seconds=0,
        reason="domain_circuit_open",
    )
    assert await broker.domain_pending_count("example.com") == 0
    assert await broker.pump_due_retries() == 1
    deferred = await broker.read_task(block_ms=10)

    assert deferred is not None
    assert deferred.task.attempt == 2


async def test_move_to_dlq_removes_domain_pending(broker: RedisStreamsBroker) -> None:
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    message = await broker.read_task(block_ms=10)
    assert message is not None
    failure = TaskFailure(
        task=message.task,
        error_type="ValidationScraperError",
        error_message="bad shape",
        retryable=False,
        stream_message_id=message.stream_message_id,
    )

    await broker.move_to_dlq(message_id=message.stream_message_id, failure=failure)

    assert await broker.stream_length(broker.dlq_stream) == 1
    assert await broker.domain_pending_count("example.com") == 0


async def test_access_challenge_park_and_resume_is_atomic(
    broker: RedisStreamsBroker,
) -> None:
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
        attempt=2,
    )
    await broker.enqueue_task(task, dedupe_ttl_seconds=60)
    message = await broker.read_task(block_ms=10)
    assert message is not None
    now = datetime.now(UTC)
    challenge = AccessChallenge(
        task=message.task,
        reason="captcha",
        detected_at=now,
        expires_at=now + timedelta(hours=1),
    )

    await broker.park_access_challenge(
        message_id=message.stream_message_id,
        challenge=challenge,
    )

    parked = await broker.read_access_challenges()
    assert len(parked) == 1
    assert await broker.domain_pending_count("example.com") == 0

    challenge_message_id = parked[0].stream_message_id
    pending = OperatorApprovalRequest(
        challenge_message_id=challenge_message_id,
        task_id=challenge.task.task_id,
        tenant_id=challenge.task.tenant_id,
        capability=ApprovalCapability.CHALLENGE_RESUME,
        target_scope=task_guard_scope(challenge.task),
        task_digest=approval_task_digest(challenge.task),
        purpose="Возобновить одну припаркованную интеграционную задачу",
        requested_by="integration-requester",
        requested_at=now,
        expires_at=now + timedelta(minutes=30),
    )
    assert await broker.store_approval_request(pending) is True
    unsigned_lease = ApprovalLease(
        request_id=pending.request_id,
        challenge_message_id=challenge_message_id,
        task_id=pending.task_id,
        tenant_id=pending.tenant_id,
        capability=pending.capability,
        target_scope=pending.target_scope,
        task_digest=pending.task_digest,
        purpose=pending.purpose,
        approved_by="integration-operator",
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
        signature="0" * 64,
    )
    lease = ApprovalSigner(APPROVAL_SIGNING_KEY).sign(unsigned_lease)
    approved = OperatorApprovalRequest.model_validate(
        {
            **pending.model_dump(mode="python"),
            "state": ApprovalRequestState.APPROVED,
            "approved_by": "integration-operator",
            "approved_at": now,
            "approval_id": lease.approval_id,
        }
    )
    assert await broker.activate_approval_request(
        pending=pending,
        approved=approved,
        lease=lease,
    ) is True

    new_id = await broker.resume_access_challenge_with_approval(
        message_id=challenge_message_id,
        lease=lease,
    )
    resumed = await broker.read_task(block_ms=10)

    assert new_id is not None
    assert resumed is not None
    assert resumed.task.attempt == 1
    assert resumed.task.approval is not None
    assert resumed.task.approval.approval_id == lease.approval_id
    bound = await broker.get_approval_lease(lease.approval_id)
    assert bound is not None
    assert bound.state == ApprovalLeaseState.BOUND
    assert await broker.claim_task_approval(
        task=resumed.task,
        stream_message_id=resumed.stream_message_id,
    ) is True
    consumed = await broker.get_approval_lease(lease.approval_id)
    assert consumed is not None
    assert consumed.state == ApprovalLeaseState.CONSUMED
    assert await broker.stream_length(broker.access_challenge_stream) == 0


async def test_approval_request_denial_is_atomic(
    broker: RedisStreamsBroker,
) -> None:
    now = datetime.now(UTC)
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
    )
    pending = OperatorApprovalRequest(
        challenge_message_id="denial-challenge-1",
        task_id=task.task_id,
        tenant_id=task.tenant_id,
        target_scope=task_guard_scope(task),
        task_digest=approval_task_digest(task),
        purpose="Получить явный отказ из Redis CAS",
        requested_by="integration-requester",
        requested_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    assert await broker.store_approval_request(pending) is True
    denied = OperatorApprovalRequest.model_validate(
        {
            **pending.model_dump(mode="python"),
            "state": ApprovalRequestState.DENIED,
            "denied_by": "integration-denier",
            "denied_at": now,
            "denial_reason": "Оператор явно отклонил этот запуск",
        }
    )

    assert await broker.deny_approval_request(pending=pending, denied=denied) is True
    assert await broker.deny_approval_request(pending=pending, denied=denied) is False
    stored = await broker.get_approval_request(pending.request_id)

    assert stored is not None
    assert stored.state == ApprovalRequestState.DENIED
    assert stored.denied_by == "integration-denier"


async def test_malformed_task_is_quarantined_and_acked(broker: RedisStreamsBroker) -> None:
    client = broker._require_client()
    await client.xadd(broker.task_stream, {"payload": '{"not":"a task"}'})

    message = await broker.read_task(block_ms=10)

    assert message is None
    assert await broker.stream_length(broker.malformed_stream) == 1


async def test_dlq_requeue_resets_attempt_and_deletes_dlq_entry(
    broker: RedisStreamsBroker,
) -> None:
    task = ScrapeTask(
        target_url="https://example.com/a",
        parser_type="company_profile",
        attempt=3,
    )
    failure = TaskFailure(
        task=task,
        error_type="ValidationScraperError",
        error_message="bad shape",
        retryable=False,
    )
    client = broker._require_client()
    dlq_id = await client.xadd(broker.dlq_stream, {"payload": failure.model_dump_json()})

    new_id = await broker.requeue_dlq_message(message_id=dlq_id)
    message = await broker.read_task(block_ms=10)

    assert new_id is not None
    assert message is not None
    assert message.task.attempt == 1
    assert await broker.stream_length(broker.dlq_stream) == 0


async def test_audit_event_is_published(broker: RedisStreamsBroker) -> None:
    event_id = await broker.publish_audit_event(
        AuditEvent(
            action="task.enqueue",
            resource_type="task",
            outcome="accepted",
        )
    )
    client = broker._require_client()
    messages = await client.xrange(broker.audit_stream, min=event_id, max=event_id)
    payload = json.loads(messages[0][1]["payload"])

    assert payload["action"] == "task.enqueue"
    assert payload["outcome"] == "accepted"


async def test_parser_routing_isolates_worker_streams(redis_client) -> None:
    prefix = f"test:{uuid4().hex}"
    redis_url = os.getenv("INTEGRATION_REDIS_URL", "redis://localhost:6380/15")
    base_stream = f"{prefix}:tasks"
    producer = RedisStreamsBroker(
        redis_url=redis_url,
        task_stream=base_stream,
        group_name=f"{prefix}:producer",
        consumer_name="producer",
        dlq_stream=f"{prefix}:dlq",
        failed_stream=f"{prefix}:failed",
        malformed_stream=f"{prefix}:malformed",
        audit_stream=f"{prefix}:audit",
        frontier_zset=f"{prefix}:frontier",
        expired_stream=f"{prefix}:expired",
        retry_zset=f"{prefix}:retry",
        route_tasks_by_parser=True,
    )
    company_worker = RedisStreamsBroker(
        redis_url=redis_url,
        task_stream=RedisStreamsBroker.parser_task_stream(base_stream, "company_profile"),
        group_name=f"{prefix}:workers",
        consumer_name="company-worker",
        dlq_stream=f"{prefix}:dlq",
        failed_stream=f"{prefix}:failed",
        malformed_stream=f"{prefix}:malformed",
        audit_stream=f"{prefix}:audit",
        frontier_zset=f"{prefix}:frontier",
        expired_stream=f"{prefix}:expired",
        retry_zset=f"{prefix}:retry",
    )
    product_worker = RedisStreamsBroker(
        redis_url=redis_url,
        task_stream=RedisStreamsBroker.parser_task_stream(base_stream, "product_profile"),
        group_name=f"{prefix}:workers",
        consumer_name="product-worker",
        dlq_stream=f"{prefix}:dlq",
        failed_stream=f"{prefix}:failed",
        malformed_stream=f"{prefix}:malformed",
        audit_stream=f"{prefix}:audit",
        frontier_zset=f"{prefix}:frontier",
        expired_stream=f"{prefix}:expired",
        retry_zset=f"{prefix}:retry",
    )
    await producer.connect()
    await company_worker.connect()
    await product_worker.connect()
    try:
        task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
        await producer.enqueue_task(task, dedupe_ttl_seconds=60)

        assert await product_worker.read_task(block_ms=10) is None
        message = await company_worker.read_task(block_ms=10)

        assert message is not None
        assert message.task.parser_type == "company_profile"
    finally:
        await producer.close()
        await company_worker.close()
        await product_worker.close()
