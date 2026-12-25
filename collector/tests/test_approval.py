from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.approval import ApprovalSigner, approval_task_digest
from scraper_orchestration.core.contracts import (
    ApprovalBinding,
    ApprovalCapability,
    ApprovalLease,
    ApprovalLeaseState,
    ApprovalRequestState,
    OperatorApprovalRequest,
    ScrapeTask,
)


UTC = timezone.utc
SIGNING_KEY = "test-approval-signing-key-with-more-than-32-bytes"


def _unsigned_lease(task: ScrapeTask) -> ApprovalLease:
    now = datetime.now(UTC)
    return ApprovalLease(
        request_id="request-1",
        challenge_message_id="100-0",
        task_id=task.task_id,
        tenant_id=task.tenant_id,
        capability=ApprovalCapability.CHALLENGE_RESUME,
        target_scope=None,
        task_digest=approval_task_digest(task),
        purpose="Возобновить одну законно разрешённую задачу",
        approved_by="operator-1",
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        signature="0" * 64,
    )


def test_approval_task_digest_ignores_retry_and_binding_but_binds_payload() -> None:
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
        payload={"query": "one"},
        attempt=2,
    )
    digest = approval_task_digest(task)
    rebound = task.model_copy(
        update={
            "attempt": 1,
            "approval": ApprovalBinding(
                approval_id="approval-1",
                capability=ApprovalCapability.CHALLENGE_RESUME,
                task_digest=digest,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            ),
        }
    )

    assert approval_task_digest(rebound) == digest
    assert approval_task_digest(task.model_copy(update={"payload": {"query": "two"}})) != digest


def test_approval_signer_detects_immutable_grant_tampering() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")
    signer = ApprovalSigner(SIGNING_KEY)
    lease = signer.sign(_unsigned_lease(task))

    assert signer.verify(lease) is True
    assert signer.verify(lease.model_copy(update={"purpose": "Другая цель запуска"})) is False


def test_approval_signature_survives_online_state_transition() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")
    signer = ApprovalSigner(SIGNING_KEY)
    lease = signer.sign(_unsigned_lease(task))
    bound = ApprovalLease.model_validate(
        {
            **lease.model_dump(mode="python"),
            "state": ApprovalLeaseState.BOUND,
            "bound_stream_message_id": "200-0",
        }
    )

    assert signer.verify(bound) is True


def test_approval_binding_rejects_naive_expiry() -> None:
    with pytest.raises(ValidationError, match="must include a timezone"):
        ApprovalBinding(
            approval_id="approval-1",
            capability=ApprovalCapability.CHALLENGE_RESUME,
            task_digest="a" * 64,
            expires_at=datetime(2026, 7, 15, 12, 0),
        )


def test_approval_signer_rejects_short_key() -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        ApprovalSigner("short")


def test_revoked_approval_cannot_also_be_consumed() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")
    lease = ApprovalSigner(SIGNING_KEY).sign(_unsigned_lease(task))
    now = datetime.now(UTC)

    with pytest.raises(ValidationError, match="revoked approval lease"):
        ApprovalLease.model_validate(
            {
                **lease.model_dump(mode="python"),
                "state": ApprovalLeaseState.REVOKED,
                "bound_stream_message_id": "200-0",
                "consumed_at": now,
                "revoked_at": now,
                "revoked_by": "operator-1",
                "revoke_reason": "Попытка отозвать погашенный lease",
            }
        )


def test_denied_request_requires_only_denial_decision_fields() -> None:
    now = datetime.now(UTC)
    pending = OperatorApprovalRequest(
        challenge_message_id="100-0",
        task_id="task-1",
        tenant_id="tenant-1",
        task_digest="a" * 64,
        purpose="Получить явное решение оператора по задаче",
        requested_by="requester-1",
        requested_at=now,
        expires_at=now + timedelta(minutes=5),
    )

    denied = OperatorApprovalRequest.model_validate(
        {
            **pending.model_dump(mode="python"),
            "state": ApprovalRequestState.DENIED,
            "denied_by": "denier-1",
            "denied_at": now,
            "denial_reason": "Оператор отклонил повторный запуск",
        }
    )

    assert denied.state is ApprovalRequestState.DENIED
    with pytest.raises(ValidationError, match="must not carry approval fields"):
        OperatorApprovalRequest.model_validate(
            {
                **denied.model_dump(mode="python"),
                "approved_by": "approver-1",
                "approved_at": now,
                "approval_id": "approval-1",
            }
        )
