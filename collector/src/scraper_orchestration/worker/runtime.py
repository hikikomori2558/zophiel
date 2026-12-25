from __future__ import annotations

import asyncio
import os
import socket
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

UTC = timezone.utc

import structlog

from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ProxyFeedbackAction,
    ProxyFeedbackEvent,
    ProxyMode,
    ScrapeTask,
    TaskFailure,
    WorkerHeartbeat,
    WorkerStatus,
)
from scraper_orchestration.core.exceptions import (
    AccessChallengeRequiredError,
    AntibotBlockedError,
    ApprovalLeaseInvalidError,
    BrowserCrashError,
    DeadlineExceededError,
    ProxyNetworkError,
    ScraperError,
    TaskExecutionTimeoutError,
)
from scraper_orchestration.observability.audit import AuditEvent
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.observability.metrics import (
    TASK_DURATION,
    TASK_LEASE_REFRESH_FAILED,
    TASK_LEASE_REFRESHED,
    TASKS_CONSUMED,
    TASKS_DLQ,
    TASKS_FAILED,
    TASKS_RECLAIMED,
    TASKS_RETRIED,
    TASKS_SUCCEEDED,
    WORKER_STATUS,
)
from scraper_orchestration.observability.tracing import task_span
from scraper_orchestration.proxy.client import ProxyCoreClient, ProxyGate
from scraper_orchestration.resilience.backpressure import WorkerBackpressureSignal
from scraper_orchestration.resilience.circuit_breaker import DomainCircuitBreaker
from scraper_orchestration.resilience.rate_limiter import DomainRateLimiter
from scraper_orchestration.resilience.retry import RetryPolicy
from scraper_orchestration.storage.artifacts import ArtifactStoreBackend
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker, StreamTaskMessage
from scraper_orchestration.worker.base import BaseScraperWorker
from scraper_orchestration.worker.health import WorkerHealthState


@dataclass(frozen=True)
class WorkerRuntimeConfig:
    concurrency: int = 1
    poll_timeout_ms: int = 5_000
    heartbeat_interval_seconds: float = 15.0
    task_timeout_seconds: float = 240.0
    pending_reclaim_min_idle_ms: int = 300_000
    pending_reclaim_count: int = 10
    task_lease_renew_interval_seconds: float = 60.0
    redis_reconnect_base_delay_seconds: float = 1.0
    redis_reconnect_max_delay_seconds: float = 30.0
    require_proxy_ready: bool = True
    proxy_check_interval_seconds: float = 10.0
    min_proxy_active: int = 10
    min_proxy_connect_capable: int = 5
    min_proxy_success_rate: float = 0.60
    max_proxy_consecutive_failures: int = 10
    domain_circuit_breaker_enabled: bool = True
    domain_failure_threshold: int = 5
    domain_cooldown_seconds: float = 300.0
    poison_pill_threshold: int = 3
    proxy_session_integration_enabled: bool = False
    access_challenge_ttl_seconds: int = 86_400


class WorkerRuntime:
    def __init__(
        self,
        *,
        worker: BaseScraperWorker,
        broker: RedisStreamsBroker,
        retry_policy: RetryPolicy,
        config: WorkerRuntimeConfig,
        worker_id: str | None = None,
        proxy_client: ProxyCoreClient | None = None,
        proxy_gate: ProxyGate | None = None,
        domain_circuit_breaker: DomainCircuitBreaker | None = None,
        rate_limiter: DomainRateLimiter | None = None,
        artifact_store: ArtifactStoreBackend | None = None,
        health_state: WorkerHealthState | None = None,
    ) -> None:
        self.worker = worker
        self.broker = broker
        self.retry_policy = retry_policy
        self.config = config
        self.worker_id = (
            worker_id or f"{worker.parser_type}-{socket.gethostname()}-{uuid4().hex[:8]}"
        )
        self.proxy_client = proxy_client
        self.proxy_gate = proxy_gate or ProxyGate(
            proxy_client=proxy_client,
            require_proxy_ready=config.require_proxy_ready,
            check_interval_seconds=config.proxy_check_interval_seconds,
            min_proxy_active=config.min_proxy_active,
            min_proxy_connect_capable=config.min_proxy_connect_capable,
            min_proxy_success_rate=config.min_proxy_success_rate,
            max_proxy_consecutive_failures=config.max_proxy_consecutive_failures,
        )
        self.domain_circuit_breaker = domain_circuit_breaker
        self.rate_limiter = rate_limiter
        self.artifact_store = artifact_store
        self.health_state = health_state
        self._backpressure: WorkerBackpressureSignal | None = None
        self._stop_event = asyncio.Event()
        self._inflight: set[asyncio.Task[None]] = set()
        self._reclaimed_buffer: deque[StreamTaskMessage] = deque()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._retry_pump_task: asyncio.Task[None] | None = None
        self.log = structlog.get_logger(self.__class__.__name__).bind(
            parser_type=worker.parser_type,
            worker_id=self.worker_id,
        )
        self.worker.metrics.worker_id = self.worker_id

    async def run_forever(self) -> None:
        self.worker.metrics.current_status = WorkerStatus.STARTING
        await self._connect_broker_with_backoff()
        if self._stop_event.is_set():
            await self._drain_and_close()
            return
        self._backpressure = WorkerBackpressureSignal(
            broker=self.broker,
            dlq_stream=self.broker.dlq_stream,
        )
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="worker-heartbeat")
        self._retry_pump_task = asyncio.create_task(self._retry_pump_loop(), name="retry-pump")
        self.worker.metrics.current_status = WorkerStatus.IDLE
        self.log.info("worker_runtime_started", concurrency=self.config.concurrency)

        try:
            while not self._stop_event.is_set():
                self._inflight = {task for task in self._inflight if not task.done()}
                if len(self._inflight) >= self.config.concurrency:
                    await asyncio.sleep(0.05)
                    continue
                if not await self.proxy_gate.allows_new_work():
                    self.worker.metrics.current_status = WorkerStatus.DEGRADED_PROXY
                    await asyncio.sleep(self.config.proxy_check_interval_seconds)
                    continue
                if self.worker.metrics.current_status == WorkerStatus.DEGRADED_PROXY:
                    self.worker.metrics.current_status = WorkerStatus.IDLE

                if self._backpressure is not None:
                    await self._backpressure.sleep_if_needed()

                try:
                    message = await self._next_message()
                except Exception as exc:
                    await self._handle_runtime_io_failure(exc)
                    continue
                if message is None:
                    continue

                task = asyncio.create_task(self._handle_message(message))
                self._inflight.add(task)
        finally:
            await self._drain_and_close()

    async def stop(self) -> None:
        self.worker.metrics.current_status = WorkerStatus.DRAINING
        self._stop_event.set()

    async def _connect_broker_with_backoff(self) -> None:
        delay = self.config.redis_reconnect_base_delay_seconds
        while not self._stop_event.is_set():
            try:
                await self.broker.connect()
                return
            except Exception as exc:
                self.worker.metrics.current_status = WorkerStatus.CRASHED
                self.log.error("redis_connect_failed", error=str(exc), retry_in_seconds=delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.config.redis_reconnect_max_delay_seconds)

    async def _handle_runtime_io_failure(self, exc: Exception) -> None:
        self.worker.metrics.current_status = WorkerStatus.CRASHED
        self.log.error("runtime_io_failure", error=str(exc))
        with suppress(Exception):
            await self.broker.close()
        await self._connect_broker_with_backoff()
        if not self._stop_event.is_set():
            self.worker.metrics.current_status = WorkerStatus.IDLE

    async def _next_message(self) -> StreamTaskMessage | None:
        if self._reclaimed_buffer:
            return self._reclaimed_buffer.popleft()

        reclaimed = await self.broker.reclaim_pending_tasks(
            min_idle_ms=self.config.pending_reclaim_min_idle_ms,
            count=min(
                self.config.pending_reclaim_count,
                max(self.config.concurrency - len(self._inflight), 1),
            ),
        )
        if reclaimed:
            TASKS_RECLAIMED.labels(self.worker.parser_type).inc(len(reclaimed))
            self.log.warning("pending_tasks_reclaimed", count=len(reclaimed))
            self._reclaimed_buffer.extend(reclaimed[1:])
            return reclaimed[0]
        return await self.broker.read_task(block_ms=self.config.poll_timeout_ms)

    async def _handle_message(self, message: StreamTaskMessage) -> None:
        task = message.task
        started_at = time.perf_counter()
        with task_span(
            "worker.handle_task",
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            domain=task.domain,
            attempt=task.attempt,
            worker_id=self.worker_id,
            stream_message_id=message.stream_message_id,
        ):
            TASKS_CONSUMED.labels(task.parser_type).inc()
            self.log.info(
                "task_received",
                task_id=task.task_id,
                stream_message_id=message.stream_message_id,
                attempt=task.attempt,
            )
            lease_task = asyncio.create_task(
                self._renew_task_lease_loop(message),
                name=f"task-lease-{message.stream_message_id}",
            )
            guard_scope: str | None = None
            preserve_proxy_session = False
            try:
                guard_scope = task_guard_scope(task)
                if task.deadline_at and task.deadline_at <= datetime.now(UTC):
                    raise DeadlineExceededError(
                        f"Task deadline {task.deadline_at.isoformat()} elapsed."
                    )
                if (
                    self.config.domain_circuit_breaker_enabled
                    and self.domain_circuit_breaker is not None
                    and not await self.domain_circuit_breaker.allows(guard_scope)
                ):
                    if task.approval is not None:
                        raise AccessChallengeRequiredError(
                            "Target circuit is open after operator-approved resume.",
                            source_id=self._task_source_id(task),
                            challenge_type="rate_limit",
                        )
                    cooldown = await self.domain_circuit_breaker.cooldown_remaining_seconds(
                        guard_scope
                    )
                    await self._defer_domain_circuit_task(message, cooldown)
                    return
                if (
                    self.rate_limiter is not None
                    and not await self.rate_limiter.allows(guard_scope)
                ):
                    if task.approval is not None:
                        raise AccessChallengeRequiredError(
                            "Rate limit blocked an operator-approved resume.",
                            source_id=self._task_source_id(task),
                            challenge_type="rate_limit",
                        )
                    await self._defer_domain_circuit_task(message, cooldown_seconds=1.0)
                    return
                if task.approval is not None:
                    # Сначала прохожу все проверки, которые могут отложить сообщение.
                    # Иначе одноразовая аренда сгорит до отсрочки из-за ограничителя
                    # темпа или circuit breaker.
                    approval_claimed = await self.broker.claim_task_approval(
                        task=task,
                        stream_message_id=message.stream_message_id,
                    )
                    if not approval_claimed:
                        raise ApprovalLeaseInvalidError(
                            "Approval lease expired, was revoked, or does not match this task."
                        )
                    await self.broker.publish_audit_event(
                        AuditEvent(
                            action="approval.consume",
                            actor=self.worker_id,
                            tenant_id=task.tenant_id,
                            resource_type="approval_lease",
                            resource_id=task.approval.approval_id,
                            outcome="accepted",
                            metadata={
                                "task_id": task.task_id,
                                "stream_message_id": message.stream_message_id,
                                "capability": task.approval.capability.value,
                                "task_digest": task.approval.task_digest,
                            },
                        )
                    )
                worker_task = self._with_proxy_session_header(
                    task,
                    enabled=self.config.proxy_session_integration_enabled,
                )
                try:
                    await asyncio.wait_for(
                        self.worker.run(worker_task),
                        timeout=self.config.task_timeout_seconds,
                    )
                except asyncio.TimeoutError as exc:
                    raise TaskExecutionTimeoutError(
                        f"Task exceeded hard timeout of {self.config.task_timeout_seconds} seconds."
                    ) from exc
                await self.broker.ack_task(message)
                if self.domain_circuit_breaker is not None:
                    await self.domain_circuit_breaker.record_success(guard_scope)
                if self.health_state is not None:
                    self.health_state.mark_healthy()
                TASKS_SUCCEEDED.labels(task.parser_type).inc()
                TASK_DURATION.labels(task.parser_type).observe(time.perf_counter() - started_at)
                self.log.info("task_acked", task_id=task.task_id)
            except asyncio.CancelledError:
                raise
            except AccessChallengeRequiredError as exc:
                preserve_proxy_session = (
                    self.config.proxy_session_integration_enabled
                    and task.proxy_mode == ProxyMode.STICKY
                    and task.proxy_session_id is not None
                )
                TASKS_FAILED.labels(task.parser_type, exc.__class__.__name__).inc()
                await self._park_access_challenge(message, exc)
            except Exception as exc:
                if self.domain_circuit_breaker is not None:
                    opened = await self.domain_circuit_breaker.record_failure(guard_scope)
                    if opened:
                        self.log.warning("target_circuit_opened", scope=guard_scope)
                self._record_poison_if_needed(exc)
                TASKS_FAILED.labels(task.parser_type, exc.__class__.__name__).inc()
                await self._handle_failure(message, exc)
            finally:
                if not preserve_proxy_session:
                    await self._release_proxy_session(task)
                lease_task.cancel()
                with suppress(asyncio.CancelledError):
                    await lease_task

    async def _park_access_challenge(
        self,
        message: StreamTaskMessage,
        exc: AccessChallengeRequiredError,
    ) -> None:
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self.config.access_challenge_ttl_seconds)
        if message.task.deadline_at is not None:
            expires_at = min(expires_at, message.task.deadline_at)
        expires_at = max(expires_at, now)
        challenge = AccessChallenge(
            task=message.task,
            source_id=exc.source_id,
            challenge_type=exc.challenge_type,
            reason=str(exc),
            detected_at=now,
            expires_at=expires_at,
            worker_id=self.worker_id,
            source_stream_message_id=message.stream_message_id,
            artifacts=await self._capture_failure_artifacts(message, exc),
        )
        await self.broker.park_access_challenge(
            message_id=message.stream_message_id,
            challenge=challenge,
        )
        self.log.warning(
            "task_parked_access_challenge",
            task_id=message.task.task_id,
            source_id=exc.source_id,
            challenge_type=exc.challenge_type,
            expires_at=expires_at.isoformat(),
            proxy_session_preserved=(
                message.task.proxy_mode == ProxyMode.STICKY
                and message.task.proxy_session_id is not None
            ),
        )

    async def _defer_domain_circuit_task(
        self,
        message: StreamTaskMessage,
        cooldown_seconds: float,
    ) -> None:
        delay = max(cooldown_seconds, 1.0)
        guard_scope = task_guard_scope(message.task)
        await self.broker.defer_task(
            original_message_id=message.stream_message_id,
            task=message.task,
            delay_seconds=delay,
            reason="domain_circuit_open",
        )
        TASKS_RETRIED.labels(message.task.parser_type).inc()
        self.log.warning(
            "task_deferred_target_circuit_open",
            task_id=message.task.task_id,
            scope=guard_scope,
            delay_seconds=delay,
        )

    async def _handle_failure(self, message: StreamTaskMessage, exc: Exception) -> None:
        task = message.task
        retryable = bool(getattr(exc, "retryable", False))
        if not isinstance(exc, ScraperError):
            retryable = False
        if task.approval is not None:
            # Одно approval не даёт право на скрытые повторы. Для повторного запуска
            # сначала нужен новый challenge/lease.
            retryable = False

        await self._publish_proxy_feedback(task, exc)

        failure = TaskFailure(
            task=task,
            error_type=exc.__class__.__name__,
            error_message=str(exc),
            retryable=retryable,
            failed_at=datetime.now(UTC),
            worker_id=self.worker_id,
            stream_message_id=message.stream_message_id,
            artifacts=await self._capture_failure_artifacts(message, exc),
        )
        retry_policy = RetryPolicy(
            max_attempts=task.max_attempts,
            base_delay_seconds=self.retry_policy.base_delay_seconds,
            max_delay_seconds=self.retry_policy.max_delay_seconds,
            jitter=self.retry_policy.jitter,
        )
        decision = retry_policy.decide(attempt=task.attempt, retryable=retryable)
        if decision.should_retry:
            await self.broker.schedule_retry(
                original_message_id=message.stream_message_id,
                task=task,
                delay_seconds=decision.delay_seconds,
                failure=failure,
            )
            TASKS_RETRIED.labels(task.parser_type).inc()
            self.log.warning(
                "task_retry_scheduled",
                task_id=task.task_id,
                delay_seconds=decision.delay_seconds,
                attempt=task.attempt,
            )
            return

        await self.broker.move_to_dlq(message_id=message.stream_message_id, failure=failure)
        TASKS_DLQ.labels(task.parser_type, failure.error_type).inc()
        self.log.error("task_moved_to_dlq", task_id=task.task_id, error_type=failure.error_type)

    def _record_poison_if_needed(self, exc: Exception) -> None:
        if self.health_state is None:
            return
        if isinstance(exc, BrowserCrashError) or bool(getattr(exc, "poisons_worker", False)):
            self.health_state.record_poison(
                threshold=self.config.poison_pill_threshold,
                reason=exc.__class__.__name__,
            )

    async def _publish_proxy_feedback(self, task, exc: Exception) -> None:
        action = None
        if isinstance(exc, ProxyNetworkError):
            action = ProxyFeedbackAction.BAN_IP
        elif isinstance(exc, AntibotBlockedError):
            action = ProxyFeedbackAction.DOWNRANK_IP
        if action is None:
            return
        event = ProxyFeedbackEvent(
            action=action,
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            domain=task.domain,
            proxy_session_id=task.proxy_session_id,
            error_type=exc.__class__.__name__,
            reason=str(exc),
        )
        try:
            await self.broker.publish_proxy_feedback(event)
        except Exception as feedback_exc:
            self.log.error(
                "proxy_feedback_publish_failed",
                task_id=task.task_id,
                error=str(feedback_exc),
            )

    async def _release_proxy_session(self, task) -> None:
        if (
            not self.config.proxy_session_integration_enabled
            or task.proxy_mode != ProxyMode.STICKY
            or task.proxy_session_id is None
            or self.proxy_client is None
        ):
            return
        try:
            await self.proxy_client.release_session(task.proxy_session_id)
            await self.broker.publish_proxy_feedback(
                ProxyFeedbackEvent(
                    action=ProxyFeedbackAction.RELEASE_SESSION,
                    task_id=task.task_id,
                    parser_type=task.parser_type,
                    tenant_id=task.tenant_id,
                    domain=task.domain,
                    proxy_session_id=task.proxy_session_id,
                    reason="task_finished",
                )
            )
        except Exception as exc:
            self.log.error(
                "proxy_session_release_failed",
                task_id=task.task_id,
                proxy_session_id=task.proxy_session_id,
                error=str(exc),
            )

    async def _capture_failure_artifacts(
        self,
        message: StreamTaskMessage,
        exc: Exception,
    ):
        try:
            worker_artifacts = await self.worker.collect_failure_artifacts(message.task, exc)
            if self.artifact_store is None:
                # Собираю даже при отключённом устойчивом хранении, чтобы воркеры могли
                # освободить буферы задачи и прочее временное диагностическое состояние.
                return []
            return await self.artifact_store.capture_failure(
                task=message.task,
                worker_id=self.worker_id,
                error_type=exc.__class__.__name__,
                error_message=str(exc),
                artifacts=worker_artifacts,
            )
        except Exception as artifact_exc:
            self.log.error(
                "failure_artifact_capture_failed",
                task_id=message.task.task_id,
                error=str(artifact_exc),
            )
            return []

    @staticmethod
    def _with_proxy_session_header(task, *, enabled: bool = False):
        if (
            not enabled
            or task.proxy_mode != ProxyMode.STICKY
            or task.proxy_session_id is None
        ):
            return task
        headers = dict(task.headers)
        headers.setdefault("X-Proxy-Session", task.proxy_session_id)
        return task.model_copy(update={"headers": headers})

    @staticmethod
    def _task_source_id(task: ScrapeTask) -> str | None:
        source_id = task.payload.get("source_id")
        return source_id if isinstance(source_id, str) and source_id else None

    async def _renew_task_lease_loop(self, message: StreamTaskMessage) -> None:
        while not self._stop_event.is_set():
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.config.task_lease_renew_interval_seconds,
                )
                return
            try:
                refreshed = await self.broker.refresh_task_lease(message.stream_message_id)
                if not refreshed:
                    TASK_LEASE_REFRESH_FAILED.labels(message.task.parser_type).inc()
                    self.log.warning(
                        "task_lease_refresh_missed",
                        task_id=message.task.task_id,
                        stream_message_id=message.stream_message_id,
                    )
                else:
                    TASK_LEASE_REFRESHED.labels(message.task.parser_type).inc()
            except Exception as exc:
                TASK_LEASE_REFRESH_FAILED.labels(message.task.parser_type).inc()
                self.log.error(
                    "task_lease_refresh_failed",
                    task_id=message.task.task_id,
                    stream_message_id=message.stream_message_id,
                    error=str(exc),
                )

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._emit_heartbeat()
            except Exception as exc:
                self.log.error("heartbeat_emit_failed", error=str(exc))
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.config.heartbeat_interval_seconds,
                )
        await self._emit_heartbeat()

    async def _retry_pump_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                moved = await self.broker.pump_due_retries()
                if moved:
                    self.log.info("retry_tasks_requeued", moved=moved)
            except Exception as exc:
                self.log.error("retry_pump_failed", error=str(exc))
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)

    async def _emit_heartbeat(self) -> None:
        self.worker.metrics.last_seen_at = datetime.now(UTC)
        heartbeat = WorkerHeartbeat(
            worker_id=self.worker_id,
            parser_type=self.worker.parser_type,
            status=self.worker.metrics.current_status,
            pid=os.getpid(),
            hostname=socket.gethostname(),
            concurrency=self.config.concurrency,
            metrics=self.worker.metrics,
        )
        for status in WorkerStatus:
            WORKER_STATUS.labels(self.worker_id, self.worker.parser_type, status.value).set(
                1 if status == self.worker.metrics.current_status else 0
            )
        await self.broker.heartbeat(heartbeat)

    async def _drain_and_close(self) -> None:
        self.worker.metrics.current_status = WorkerStatus.DRAINING
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
        if self._retry_pump_task is not None:
            self._retry_pump_task.cancel()
        for task in (self._heartbeat_task, self._retry_pump_task):
            if task is not None:
                with suppress(asyncio.CancelledError):
                    await task

        if self._inflight:
            await asyncio.gather(*self._inflight, return_exceptions=True)
        self.worker.metrics.current_status = WorkerStatus.STOPPED
        with suppress(Exception):
            await self._emit_heartbeat()
        with suppress(Exception):
            await self.broker.remove_worker_from_registry(self.worker_id)
        await self.broker.close()
        self.log.info("worker_runtime_stopped")
