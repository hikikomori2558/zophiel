from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as redis
from pydantic import ValidationError

UTC = timezone.utc

from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ApprovalBinding,
    ApprovalLease,
    ApprovalLeaseState,
    OperatorApprovalRequest,
    ProxyFeedbackEvent,
    ScrapeTask,
    TaskFailure,
    WorkerHeartbeat,
)
from scraper_orchestration.core.approval import ApprovalSigner, approval_task_digest
from scraper_orchestration.core.dedupe import canonical_task_dedupe_key
from scraper_orchestration.core.task_scope import task_guard_scope, target_scope_token
from scraper_orchestration.observability.audit import AuditEvent
from scraper_orchestration.transport.scripts import (
    ACK_AND_REMOVE_DOMAIN_PENDING_SCRIPT,
    APPROVE_REQUEST_SCRIPT,
    BIND_APPROVAL_AND_REQUEUE_SCRIPT,
    CLAIM_APPROVAL_SCRIPT,
    DEFER_TASK_SCRIPT,
    DENY_REQUEST_SCRIPT,
    ENQUEUE_SCRIPT,
    ENQUEUE_WITH_DEDUPE_SCRIPT,
    FRONTIER_ENQUEUE_WITH_DEDUPE_SCRIPT,
    FRONTIER_POP_DUE_SCRIPT,
    MOVE_TO_STREAM_AND_ACK_SCRIPT,
    PUMP_DUE_RETRY_SCRIPT,
    REQUEUE_DLQ_SCRIPT,
    REVOKE_APPROVAL_SCRIPT,
    SCHEDULE_RETRY_SCRIPT,
)


@dataclass(frozen=True)
class StreamTaskMessage:
    stream_message_id: str
    task: ScrapeTask


@dataclass(frozen=True)
class DlqMessage:
    stream_message_id: str
    failure: TaskFailure


@dataclass(frozen=True)
class AccessChallengeMessage:
    stream_message_id: str
    challenge: AccessChallenge


class RedisStreamsBroker:
    def __init__(
        self,
        *,
        redis_url: str,
        task_stream: str,
        group_name: str,
        consumer_name: str,
        dlq_stream: str,
        failed_stream: str,
        malformed_stream: str,
        audit_stream: str,
        frontier_zset: str,
        expired_stream: str,
        retry_zset: str,
        access_challenge_stream: str = "scraper:access-challenges",
        route_tasks_by_parser: bool = False,
        proxy_feedback_stream: str = "proxy:feedback",
        stream_maxlen: int | None = None,
        stream_approximate_trim: bool = True,
        dlq_maxlen: int | None = None,
        failed_maxlen: int | None = None,
        audit_maxlen: int | None = None,
        malformed_maxlen: int | None = None,
        access_challenge_maxlen: int | None = 10_000,
        approval_signing_key: str | None = None,
    ) -> None:
        self.redis_url = redis_url
        self.task_stream = task_stream
        self.group_name = group_name
        self.consumer_name = consumer_name
        self.dlq_stream = dlq_stream
        self.failed_stream = failed_stream
        self.malformed_stream = malformed_stream
        self.audit_stream = audit_stream
        self.frontier_zset = frontier_zset
        self.expired_stream = expired_stream
        self.retry_zset = retry_zset
        self.access_challenge_stream = access_challenge_stream
        self._approval_signer = (
            ApprovalSigner(approval_signing_key) if approval_signing_key else None
        )
        self.route_tasks_by_parser = route_tasks_by_parser
        self.proxy_feedback_stream = proxy_feedback_stream
        self.stream_maxlen = stream_maxlen
        self.stream_approximate_trim = stream_approximate_trim
        self._stream_maxlen_overrides: dict[str, int] = {}
        if dlq_maxlen is not None:
            self._stream_maxlen_overrides[self.dlq_stream] = dlq_maxlen
        if failed_maxlen is not None:
            self._stream_maxlen_overrides[self.failed_stream] = failed_maxlen
        if audit_maxlen is not None:
            self._stream_maxlen_overrides[self.audit_stream] = audit_maxlen
        if malformed_maxlen is not None:
            self._stream_maxlen_overrides[self.malformed_stream] = malformed_maxlen
        if access_challenge_maxlen is not None:
            self._stream_maxlen_overrides[
                self.access_challenge_stream
            ] = access_challenge_maxlen
        self._client: redis.Redis | None = None

    async def connect(self) -> None:
        self._client = redis.from_url(self.redis_url, decode_responses=True)
        await self._client.ping()
        await self.ensure_group()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ensure_group(self) -> None:
        client = self._require_client()
        try:
            await client.xgroup_create(self.task_stream, self.group_name, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def enqueue_task(
        self,
        task: ScrapeTask,
        *,
        dedupe_ttl_seconds: int | None = None,
        enforce_dedupe: bool = True,
        dedupe_key_is_canonical: bool = False,
    ) -> str | None:
        client = self._require_client()
        dedupe_key = (
            task.dedupe_key
            if dedupe_key_is_canonical and task.dedupe_key
            else canonical_task_dedupe_key(task)
        )
        task = task.model_copy(update={"dedupe_key": dedupe_key})
        task_stream = self._target_task_stream(task)
        scope = task_guard_scope(task)
        if enforce_dedupe and dedupe_ttl_seconds:
            result = await client.eval(
                ENQUEUE_WITH_DEDUPE_SCRIPT,
                3,
                self._dedupe_key(task.dedupe_key or task.task_id),
                task_stream,
                self._scope_pending_key(scope) if scope else "",
                task.task_id,
                int(dedupe_ttl_seconds),
                task.model_dump_json(),
            )
            return str(result) if result else None
        result = await client.eval(
            ENQUEUE_SCRIPT,
            2,
            task_stream,
            self._scope_pending_key(scope) if scope else "",
            task.model_dump_json(),
        )
        return str(result)

    async def enqueue_frontier_task(
        self,
        task: ScrapeTask,
        *,
        dedupe_ttl_seconds: int | None = None,
        enforce_dedupe: bool = True,
    ) -> str | None:
        client = self._require_client()
        task = task.model_copy(update={"dedupe_key": canonical_task_dedupe_key(task)})
        frontier_id = task.task_id
        score = self._frontier_score(task)
        payload = task.model_dump_json()
        scope = task_guard_scope(task)
        if enforce_dedupe and dedupe_ttl_seconds:
            result = await client.eval(
                FRONTIER_ENQUEUE_WITH_DEDUPE_SCRIPT,
                3,
                self._dedupe_key(task.dedupe_key or task.task_id),
                self.frontier_zset,
                self._scope_frontier_key(scope) if scope else "",
                task.task_id,
                int(dedupe_ttl_seconds),
                score,
                payload,
                frontier_id,
            )
            return str(result) if result else None
        await client.zadd(self.frontier_zset, {payload: score})
        if scope:
            await client.sadd(self._scope_frontier_key(scope), frontier_id)
        return frontier_id

    async def pump_frontier(self, *, limit: int = 100) -> dict[str, int]:
        client = self._require_client()
        now_ms = int(time.time() * 1000)
        items = await client.eval(
            FRONTIER_POP_DUE_SCRIPT,
            1,
            self.frontier_zset,
            self._max_due_frontier_score(now_ms),
            limit,
        )
        moved = 0
        expired = 0
        for item in items:
            task = ScrapeTask.model_validate_json(item)
            scope = task_guard_scope(task)
            if scope:
                await client.srem(self._scope_frontier_key(scope), task.task_id)
            if task.deadline_at and task.deadline_at <= datetime.now(UTC):
                await self._expire_task(task, reason="deadline_exceeded")
                expired += 1
                continue
            await self.enqueue_task(
                task,
                enforce_dedupe=False,
                dedupe_key_is_canonical=True,
            )
            moved += 1
        return {"moved": moved, "expired": expired}

    async def publish_audit_event(self, event: AuditEvent) -> str:
        client = self._require_client()
        return await self._xadd(self.audit_stream, {"payload": event.model_dump_json()})

    @property
    def approval_enabled(self) -> bool:
        return self._approval_signer is not None

    async def store_approval_request(self, request: OperatorApprovalRequest) -> bool:
        """Храню approval request отдельно от challenge и задачи.

        Ключ живёт только до ``expires_at``. Повторная запись того же ID
        запрещена, чтобы два оператора не перетёрли решение друг друга.
        """

        client = self._require_client()
        ttl = self._ttl_until(request.expires_at)
        result = await client.set(
            self._approval_request_key(request.request_id),
            request.model_dump_json(),
            ex=ttl,
            nx=True,
        )
        return bool(result)

    async def get_approval_request(
        self,
        request_id: str,
    ) -> OperatorApprovalRequest | None:
        client = self._require_client()
        payload = await client.get(self._approval_request_key(request_id))
        if not isinstance(payload, str):
            return None
        return OperatorApprovalRequest.model_validate_json(payload)

    async def activate_approval_request(
        self,
        *,
        pending: OperatorApprovalRequest,
        approved: OperatorApprovalRequest,
        lease: ApprovalLease,
    ) -> bool:
        """CAS-перевод request в approved и выдача lease одним Redis script."""

        if self._approval_signer is None:
            raise RuntimeError("approval signing is not configured")
        if not self._approval_signer.verify(lease):
            raise ValueError("approval lease signature is invalid")
        client = self._require_client()
        result = await client.eval(
            APPROVE_REQUEST_SCRIPT,
            2,
            self._approval_request_key(pending.request_id),
            self._approval_lease_key(lease.approval_id),
            pending.request_id,
            approved.model_dump_json(),
            lease.model_dump_json(),
            self._ttl_until(approved.expires_at),
            self._ttl_until(lease.expires_at),
            approved.expires_at.timestamp(),
            lease.expires_at.timestamp(),
        )
        return int(result) == 1

    async def get_approval_lease(self, approval_id: str) -> ApprovalLease | None:
        client = self._require_client()
        payload = await client.get(self._approval_lease_key(approval_id))
        if not isinstance(payload, str):
            return None
        lease = ApprovalLease.model_validate_json(payload)
        if self._approval_signer is None:
            raise RuntimeError("approval signing is not configured")
        if not self._approval_signer.verify(lease):
            raise ValueError("approval lease signature is invalid")
        return lease

    async def deny_approval_request(
        self,
        *,
        pending: OperatorApprovalRequest,
        denied: OperatorApprovalRequest,
    ) -> bool:
        """Атомарно фиксирую явный отказ оператора без выдачи lease."""

        result = await self._require_client().eval(
            DENY_REQUEST_SCRIPT,
            1,
            self._approval_request_key(pending.request_id),
            pending.request_id,
            denied.model_dump_json(),
            self._ttl_until(denied.expires_at),
            denied.expires_at.timestamp(),
        )
        return int(result) == 1

    async def get_access_challenge(self, message_id: str) -> AccessChallenge | None:
        client = self._require_client()
        messages = await client.xrange(
            self.access_challenge_stream,
            min=message_id,
            max=message_id,
            count=1,
        )
        if not messages:
            return None
        payload = messages[0][1].get("payload")
        if not isinstance(payload, str):
            return None
        challenge = AccessChallenge.model_validate_json(payload)
        if challenge.expires_at <= datetime.now(UTC):
            await client.xdel(self.access_challenge_stream, message_id)
            return None
        return challenge

    async def resume_access_challenge_with_approval(
        self,
        *,
        message_id: str,
        lease: ApprovalLease,
        reset_attempt: bool = True,
    ) -> str | None:
        """Привязываю lease к одной Redis message и атомарно возвращаю task в queue."""

        if self._approval_signer is None:
            raise RuntimeError("approval signing is not configured")
        if not self._approval_signer.verify(lease):
            raise ValueError("approval lease signature is invalid")
        if lease.state != ApprovalLeaseState.ACTIVE:
            raise ValueError("approval lease is not active")
        now = datetime.now(UTC)
        if lease.expires_at <= now:
            raise ValueError("approval lease expired")
        challenge = await self.get_access_challenge(message_id)
        if challenge is None:
            return None
        scope = task_guard_scope(challenge.task)
        if (
            lease.challenge_message_id != message_id
            or lease.task_id != challenge.task.task_id
            or lease.tenant_id != challenge.task.tenant_id
            or lease.target_scope != scope
            or lease.task_digest != approval_task_digest(challenge.task)
        ):
            raise ValueError("approval lease does not match the parked challenge")
        task = challenge.task
        if reset_attempt:
            task = task.model_copy(update={"attempt": 1})
        task = task.model_copy(
            update={
                "approval": ApprovalBinding(
                    approval_id=lease.approval_id,
                    capability=lease.capability,
                    task_digest=lease.task_digest,
                    expires_at=lease.expires_at,
                )
            }
        )
        task_stream = self._target_task_stream(task)
        result = await self._require_client().eval(
            BIND_APPROVAL_AND_REQUEUE_SCRIPT,
            4,
            self.access_challenge_stream,
            task_stream,
            self._scope_pending_key(scope) if scope else "",
            self._approval_lease_key(lease.approval_id),
            message_id,
            lease.approval_id,
            lease.signature,
            task.model_dump_json(),
            lease.expires_at.timestamp(),
        )
        if not result or int(result[0]) != 1:
            reason = str(result[1]) if result and len(result) > 1 else "approval_bind_failed"
            raise ValueError(reason)
        return str(result[1])

    async def claim_task_approval(
        self,
        *,
        task: ScrapeTask,
        stream_message_id: str,
    ) -> bool:
        """Перед запуском worker ещё раз проверяет и атомарно погашает approval."""

        binding = task.approval
        if binding is None or self._approval_signer is None:
            return False
        if binding.expires_at <= datetime.now(UTC):
            return False
        lease = await self.get_approval_lease(binding.approval_id)
        if lease is None or lease.expires_at <= datetime.now(UTC):
            return False
        if (
            lease.capability != binding.capability
            or lease.task_id != task.task_id
            or lease.tenant_id != task.tenant_id
            or lease.target_scope != task_guard_scope(task)
            or lease.task_digest != binding.task_digest
            or lease.task_digest != approval_task_digest(task)
        ):
            return False
        result = await self._require_client().eval(
            CLAIM_APPROVAL_SCRIPT,
            1,
            self._approval_lease_key(lease.approval_id),
            lease.approval_id,
            lease.signature,
            stream_message_id,
            datetime.now(UTC).isoformat(),
            lease.expires_at.timestamp(),
        )
        return bool(result and int(result[0]) == 1)

    async def revoke_approval_lease(
        self,
        *,
        approval_id: str,
        actor: str,
        reason: str,
    ) -> bool:
        lease = await self.get_approval_lease(approval_id)
        if lease is None:
            return False
        revoked = ApprovalLease.model_validate(
            {
                **lease.model_dump(mode="python"),
                "state": ApprovalLeaseState.REVOKED,
                "revoked_at": datetime.now(UTC),
                "revoked_by": actor,
                "revoke_reason": reason,
            }
        )
        result = await self._require_client().eval(
            REVOKE_APPROVAL_SCRIPT,
            1,
            self._approval_lease_key(lease.approval_id),
            lease.approval_id,
            lease.signature,
            revoked.model_dump_json(),
        )
        result_code = int(result)
        if result_code < 0:
            raise ValueError("approval lease cannot be revoked in its current state")
        return result_code == 1

    async def domain_pending_count(self, domain: str | None) -> int:
        if not domain:
            return 0
        return await self.scope_pending_count(target_scope_token(domain))

    async def domain_backlog_count(self, domain: str | None) -> int:
        if not domain:
            return 0
        return await self.scope_backlog_count(target_scope_token(domain))

    async def scope_pending_count(self, scope: str | None) -> int:
        if not scope:
            return 0
        client = self._require_client()
        return int(await client.scard(self._scope_pending_key(scope)))

    async def scope_backlog_count(self, scope: str | None) -> int:
        if not scope:
            return 0
        client = self._require_client()
        pending = int(await client.scard(self._scope_pending_key(scope)))
        frontier = int(await client.scard(self._scope_frontier_key(scope)))
        return pending + frontier

    async def read_task(self, *, block_ms: int = 5_000) -> StreamTaskMessage | None:
        client = self._require_client()
        response = await client.xreadgroup(
            self.group_name,
            self.consumer_name,
            {self.task_stream: ">"},
            count=1,
            block=block_ms,
        )
        if not response:
            return None
        _, messages = response[0]
        message_id, fields = messages[0]
        try:
            return StreamTaskMessage(message_id, self._parse_task_payload(fields))
        except (ValueError, ValidationError) as exc:
            await self.quarantine_malformed_task(
                message_id=message_id,
                fields=fields,
                error=str(exc),
            )
            return None

    async def reclaim_pending_tasks(
        self,
        *,
        min_idle_ms: int,
        count: int,
    ) -> list[StreamTaskMessage]:
        client = self._require_client()
        response = await client.xautoclaim(
            self.task_stream,
            self.group_name,
            self.consumer_name,
            min_idle_ms,
            start_id="0-0",
            count=count,
        )
        messages = response[1] if len(response) >= 2 else []
        reclaimed: list[StreamTaskMessage] = []
        for message_id, fields in messages:
            try:
                reclaimed.append(StreamTaskMessage(message_id, self._parse_task_payload(fields)))
            except (ValueError, ValidationError) as exc:
                await self.quarantine_malformed_task(
                    message_id=message_id,
                    fields=fields,
                    error=str(exc),
                )
        return reclaimed

    async def ack(self, message_id: str) -> None:
        client = self._require_client()
        await client.xack(self.task_stream, self.group_name, message_id)

    async def ack_task(self, message: StreamTaskMessage) -> None:
        client = self._require_client()
        scope = task_guard_scope(message.task)
        scope_key = self._scope_pending_key(scope) if scope else ""
        await client.eval(
            ACK_AND_REMOVE_DOMAIN_PENDING_SCRIPT,
            2,
            self.task_stream,
            scope_key,
            self.group_name,
            message.stream_message_id,
            self._pending_ref(self.task_stream, message.stream_message_id),
        )

    async def refresh_task_lease(self, message_id: str) -> bool:
        client = self._require_client()
        claimed = await client.xclaim(
            self.task_stream,
            self.group_name,
            self.consumer_name,
            min_idle_time=0,
            message_ids=[message_id],
        )
        return bool(claimed)

    async def schedule_retry(
        self,
        *,
        original_message_id: str,
        task: ScrapeTask,
        delay_seconds: float,
        failure: TaskFailure,
    ) -> None:
        client = self._require_client()
        next_task = task.model_copy(update={"attempt": task.attempt + 1})
        due_at = time.time() + delay_seconds
        retry_payload = {
            "task": next_task.model_dump(mode="json"),
            "failure": failure.model_dump(mode="json"),
            "original_message_id": original_message_id,
        }
        scope = task_guard_scope(task)
        await client.eval(
            SCHEDULE_RETRY_SCRIPT,
            4,
            self.retry_zset,
            self.failed_stream,
            self.task_stream,
            self._scope_pending_key(scope) if scope else "",
            due_at,
            json.dumps(retry_payload, ensure_ascii=False, default=str),
            failure.model_dump_json(),
            self.group_name,
            original_message_id,
            self._pending_ref(self.task_stream, original_message_id),
            self._stream_maxlen_arg(self.failed_stream),
            self._stream_trim_arg(),
        )

    async def defer_task(
        self,
        *,
        original_message_id: str,
        task: ScrapeTask,
        delay_seconds: float,
        reason: str,
    ) -> None:
        client = self._require_client()
        due_at = time.time() + delay_seconds
        retry_payload = {
            "task": task.model_dump(mode="json"),
            "deferred": True,
            "reason": reason,
            "original_message_id": original_message_id,
        }
        scope = task_guard_scope(task)
        await client.eval(
            DEFER_TASK_SCRIPT,
            3,
            self.retry_zset,
            self.task_stream,
            self._scope_pending_key(scope) if scope else "",
            due_at,
            json.dumps(retry_payload, ensure_ascii=False, default=str),
            self.group_name,
            original_message_id,
            self._pending_ref(self.task_stream, original_message_id),
        )

    async def move_to_dlq(self, *, message_id: str, failure: TaskFailure) -> None:
        client = self._require_client()
        scope = task_guard_scope(failure.task)
        await client.eval(
            MOVE_TO_STREAM_AND_ACK_SCRIPT,
            3,
            self.dlq_stream,
            self.task_stream,
            self._scope_pending_key(scope) if scope else "",
            failure.model_dump_json(),
            self.group_name,
            message_id,
            self._pending_ref(self.task_stream, message_id),
            self._stream_maxlen_arg(self.dlq_stream),
            self._stream_trim_arg(),
        )

    async def park_access_challenge(
        self,
        *,
        message_id: str,
        challenge: AccessChallenge,
    ) -> None:
        """Атомарно паркую задачу с challenge и подтверждаю worker lease."""

        client = self._require_client()
        scope = task_guard_scope(challenge.task)
        await client.eval(
            MOVE_TO_STREAM_AND_ACK_SCRIPT,
            3,
            self.access_challenge_stream,
            self.task_stream,
            self._scope_pending_key(scope) if scope else "",
            challenge.model_dump_json(),
            self.group_name,
            message_id,
            self._pending_ref(self.task_stream, message_id),
            self._stream_maxlen_arg(self.access_challenge_stream),
            self._stream_trim_arg(),
        )

    async def quarantine_malformed_task(
        self,
        *,
        message_id: str,
        fields: dict[str, Any],
        error: str,
    ) -> None:
        client = self._require_client()
        payload = {
            "source_stream": self.task_stream,
            "source_message_id": message_id,
            "fields": fields,
            "error": error,
            "quarantined_at": time.time(),
        }
        await client.eval(
            MOVE_TO_STREAM_AND_ACK_SCRIPT,
            3,
            self.malformed_stream,
            self.task_stream,
            "",
            json.dumps(payload, ensure_ascii=False, default=str),
            self.group_name,
            message_id,
            self._pending_ref(self.task_stream, message_id),
            self._stream_maxlen_arg(self.malformed_stream),
            self._stream_trim_arg(),
        )

    async def pump_due_retries(self, *, limit: int = 100) -> int:
        client = self._require_client()
        now = time.time()
        due_items = await client.eval(
            PUMP_DUE_RETRY_SCRIPT,
            1,
            self.retry_zset,
            now,
            limit,
        )
        moved = 0
        for item in due_items:
            payload = json.loads(item)
            task = ScrapeTask.model_validate(payload["task"])
            await self.enqueue_task(
                task,
                enforce_dedupe=False,
                dedupe_key_is_canonical=True,
            )
            moved += 1
        return moved

    async def heartbeat(self, heartbeat: WorkerHeartbeat, *, ttl_seconds: int = 60) -> None:
        client = self._require_client()
        key = f"scraper:worker:{heartbeat.worker_id}:heartbeat"
        pipe = client.pipeline()
        pipe.set(key, heartbeat.model_dump_json(), ex=ttl_seconds)
        pipe.sadd("scraper:active_workers", heartbeat.worker_id)
        await pipe.execute()

    async def remove_worker_from_registry(self, worker_id: str) -> None:
        client = self._require_client()
        await client.srem("scraper:active_workers", worker_id)

    async def publish_proxy_feedback(self, event: ProxyFeedbackEvent) -> str:
        client = self._require_client()
        return await self._xadd(
            self.proxy_feedback_stream,
            {"payload": event.model_dump_json()},
        )

    async def list_worker_heartbeats(self) -> list[WorkerHeartbeat]:
        client = self._require_client()
        worker_ids = await client.smembers("scraper:active_workers")
        heartbeats: list[WorkerHeartbeat] = []
        for worker_id in worker_ids:
            payload = await client.get(f"scraper:worker:{worker_id}:heartbeat")
            if payload:
                heartbeats.append(WorkerHeartbeat.model_validate_json(payload))
        return sorted(heartbeats, key=lambda item: item.emitted_at, reverse=True)

    async def read_dlq(self, *, count: int = 50) -> list[DlqMessage]:
        client = self._require_client()
        messages = await client.xrevrange(self.dlq_stream, count=count)
        failures: list[DlqMessage] = []
        for message_id, fields in messages:
            payload = fields.get("payload")
            if isinstance(payload, str):
                failures.append(
                    DlqMessage(
                        stream_message_id=message_id,
                        failure=TaskFailure.model_validate_json(payload),
                    )
                )
        return failures

    async def read_access_challenges(
        self,
        *,
        count: int = 50,
    ) -> list[AccessChallengeMessage]:
        client = self._require_client()
        messages = await client.xrevrange(self.access_challenge_stream, count=count)
        challenges: list[AccessChallengeMessage] = []
        expired_ids: list[str] = []
        now = datetime.now(UTC)
        for message_id, fields in messages:
            payload = fields.get("payload")
            if isinstance(payload, str):
                challenge = AccessChallenge.model_validate_json(payload)
                if challenge.expires_at <= now:
                    expired_ids.append(message_id)
                    continue
                challenges.append(
                    AccessChallengeMessage(
                        stream_message_id=message_id,
                        challenge=challenge,
                    )
                )
        if expired_ids:
            await client.xdel(self.access_challenge_stream, *expired_ids)
        return challenges

    async def requeue_dlq_message(
        self,
        *,
        message_id: str,
        reset_attempt: bool = True,
        delete_from_dlq: bool = True,
    ) -> str | None:
        client = self._require_client()
        messages = await client.xrange(self.dlq_stream, min=message_id, max=message_id, count=1)
        if not messages:
            return None
        _, fields = messages[0]
        payload = fields.get("payload")
        if not isinstance(payload, str):
            return None
        failure = TaskFailure.model_validate_json(payload)
        task = failure.task
        if reset_attempt:
            task = task.model_copy(update={"attempt": 1})
        task_stream = self._target_task_stream(task)
        scope = task_guard_scope(task)
        result = await client.eval(
            REQUEUE_DLQ_SCRIPT,
            3,
            self.dlq_stream,
            task_stream,
            self._scope_pending_key(scope) if scope else "",
            message_id,
            task.model_dump_json(),
            "true" if delete_from_dlq else "false",
        )
        return str(result) if result else None

    async def mark_task_started(self, message: StreamTaskMessage) -> None:
        await self._add_domain_pending(message.task, message.stream_message_id)

    async def mark_task_finished(self, message: StreamTaskMessage) -> None:
        await self._remove_domain_pending(message.task, message_id=message.stream_message_id)

    async def stream_length(self, stream: str) -> int:
        client = self._require_client()
        return int(await client.xlen(stream))

    async def frontier_length(self) -> int:
        client = self._require_client()
        return int(await client.zcard(self.frontier_zset))

    async def _xadd(self, stream: str, fields: dict[str, str]) -> str:
        client = self._require_client()
        maxlen = self._stream_maxlen_overrides.get(stream, self.stream_maxlen)
        if maxlen is not None:
            return await client.xadd(
                stream,
                fields,
                maxlen=maxlen,
                approximate=self.stream_approximate_trim,
            )
        return await client.xadd(stream, fields)

    def _stream_maxlen_arg(self, stream: str) -> str:
        maxlen = self._stream_maxlen_overrides.get(stream, self.stream_maxlen)
        return str(maxlen) if maxlen is not None else "0"

    def _stream_trim_arg(self) -> str:
        return "true" if self.stream_approximate_trim else "false"

    def _require_client(self) -> redis.Redis:
        if self._client is None:
            raise RuntimeError("RedisStreamsBroker.connect() must be called before use.")
        return self._client

    @staticmethod
    def _dedupe_key(dedupe_key: str) -> str:
        return f"scraper:dedupe:{dedupe_key}"

    @staticmethod
    def _approval_request_key(request_id: str) -> str:
        return f"scraper:approval-request:{request_id}"

    @staticmethod
    def _approval_lease_key(approval_id: str) -> str:
        return f"scraper:approval-lease:{approval_id}"

    @staticmethod
    def _ttl_until(expires_at: datetime) -> int:
        ttl = math.ceil((expires_at - datetime.now(UTC)).total_seconds())
        if ttl <= 0:
            raise ValueError("approval record is already expired")
        return ttl

    @staticmethod
    def _scope_pending_key(scope: str) -> str:
        return f"scraper:scope:{scope}:pending"

    @staticmethod
    def _scope_frontier_key(scope: str) -> str:
        return f"scraper:scope:{scope}:frontier"

    async def _add_domain_pending(self, task: ScrapeTask, message_id: str) -> None:
        scope = task_guard_scope(task)
        if not scope:
            return
        client = self._require_client()
        await client.sadd(
            self._scope_pending_key(scope),
            self._pending_ref(self._target_task_stream(task), message_id),
        )

    async def _remove_domain_pending(
        self,
        task: ScrapeTask,
        *,
        message_id: str | None = None,
    ) -> None:
        scope = task_guard_scope(task)
        if not scope:
            return
        client = self._require_client()
        if message_id is not None:
            await client.srem(
                self._scope_pending_key(scope),
                self._pending_ref(self._target_task_stream(task), message_id),
            )

    async def _expire_task(self, task: ScrapeTask, *, reason: str) -> None:
        client = self._require_client()
        payload = {
            "task": task.model_dump(mode="json"),
            "reason": reason,
            "expired_at": time.time(),
        }
        await self._xadd(
            self.expired_stream,
            {"payload": json.dumps(payload, ensure_ascii=False, default=str)},
        )

    @staticmethod
    def _frontier_score(task: ScrapeTask) -> int:
        created_ms = int(task.created_at.timestamp() * 1000)
        due_ms = created_ms
        return max(0, task.priority) * 10_000_000_000_000 + due_ms

    @staticmethod
    def _max_due_frontier_score(now_ms: int) -> int:
        return 999_999 * 10_000_000_000_000 + now_ms

    @staticmethod
    def _parse_task_payload(fields: dict[str, Any]) -> ScrapeTask:
        payload = fields.get("payload")
        if not isinstance(payload, str):
            raise ValueError("Redis stream message is missing a string 'payload' field.")
        return ScrapeTask.model_validate_json(payload)

    def _target_task_stream(self, task: ScrapeTask) -> str:
        if not self.route_tasks_by_parser:
            return self.task_stream
        return self.parser_task_stream(self.task_stream, task.parser_type)

    @staticmethod
    def parser_task_stream(base_stream: str, parser_type: str) -> str:
        return f"{base_stream}:{parser_type}"

    @staticmethod
    def _pending_ref(stream: str, message_id: str) -> str:
        return f"{stream}:{message_id}"
