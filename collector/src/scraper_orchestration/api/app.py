from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field

from scraper_orchestration.api.auth import TokenAuthenticator
from scraper_orchestration.config import Settings, get_settings
from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ApprovalCapability,
    ApprovalLease,
    ApprovalLeaseState,
    ApprovalRequestState,
    OperatorApprovalRequest,
    ProxyMode,
    ScrapeTask,
    TaskFailure,
    WorkerHeartbeat,
)
from scraper_orchestration.core.approval import ApprovalSigner, approval_task_digest
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.core.tool_policy import (
    enrich_task_with_default_proxy,
    task_proxy_validation_error,
)
from scraper_orchestration.observability.audit import AuditEvent
from scraper_orchestration.observability.metrics import (
    PROXY_CORE_CONNECT_CAPABLE,
    PROXY_CORE_READY,
    REDIS_STREAM_LENGTH,
    TASKS_DEDUPED,
)
from scraper_orchestration.observability.tracing import task_span
from scraper_orchestration.proxy.client import ProxyCoreClient
from scraper_orchestration.parsers.registry import PARSER_REGISTRY
from scraper_orchestration.resilience.admission import AdmissionController, AdmissionSnapshot
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer
from scraper_orchestration.regional.catalog import RegionalSourceCatalog
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker


UTC = timezone.utc


class EnqueueResponse(BaseModel):
    task_id: str
    stream_message_id: str | None
    duplicate: bool = False
    proxy_session_id: str | None = None


class StreamOverview(BaseModel):
    task_stream: int
    frontier: int
    failed_stream: int
    dlq_stream: int
    malformed_stream: int
    expired_stream: int
    access_challenge_stream: int


class DlqEntry(BaseModel):
    stream_message_id: str
    failure: TaskFailure


class RequeueResponse(BaseModel):
    source_stream_message_id: str
    new_stream_message_id: str


class AccessChallengeEntry(BaseModel):
    stream_message_id: str
    challenge: AccessChallenge


class AccessChallengeResumeRequest(BaseModel):
    approval_id: str = Field(min_length=1, max_length=128)

    model_config = ConfigDict(extra="forbid")


class ApprovalRequestCreateInput(BaseModel):
    purpose: str = Field(min_length=8, max_length=1_000)
    lease_ttl_seconds: int = Field(default=300, ge=60, le=3_600)

    model_config = ConfigDict(extra="forbid")


class ApprovalDecisionInput(BaseModel):
    approved: Literal[True]

    model_config = ConfigDict(extra="forbid")


class ApprovalDenialInput(BaseModel):
    reason: str = Field(min_length=8, max_length=1_000)

    model_config = ConfigDict(extra="forbid")


class ApprovalRevocationInput(BaseModel):
    reason: str = Field(min_length=8, max_length=1_000)

    model_config = ConfigDict(extra="forbid")


class RegionalSourceSummary(BaseModel):
    source_id: str
    country_code: str
    title: str
    run_state: str
    access: str
    transport: str
    endpoint_url: str | None
    profile_revision: str
    verified_at: str
    source_schema: str


class ApiState:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.broker = RedisStreamsBroker(
            redis_url=settings.redis_url,
            task_stream=settings.redis_task_stream,
            group_name=settings.redis_consumer_group,
            consumer_name="control-api",
            dlq_stream=settings.redis_dlq_stream,
            failed_stream=settings.redis_failed_stream,
            malformed_stream=settings.redis_malformed_stream,
            audit_stream=settings.redis_audit_stream,
            frontier_zset=settings.redis_frontier_zset,
            expired_stream=settings.redis_expired_stream,
            retry_zset=settings.redis_retry_zset,
            access_challenge_stream=settings.redis_access_challenge_stream,
            route_tasks_by_parser=True,
            proxy_feedback_stream=settings.redis_proxy_feedback_stream,
            stream_maxlen=settings.redis_stream_maxlen,
            dlq_maxlen=settings.redis_dlq_maxlen,
            failed_maxlen=settings.redis_failed_maxlen,
            audit_maxlen=settings.redis_audit_maxlen,
            malformed_maxlen=settings.redis_malformed_maxlen,
            access_challenge_maxlen=settings.redis_access_challenge_maxlen,
            approval_signing_key=settings.approval_signing_key,
        )
        self.approval_signer = (
            ApprovalSigner(settings.approval_signing_key)
            if settings.approval_signing_key
            else None
        )
        self.admission = AdmissionController(
            enabled=settings.admission_enabled,
            max_task_stream_length=settings.admission_max_task_stream_length,
            max_tasks_per_domain=settings.admission_max_tasks_per_domain,
            target_authorizer=TargetAuthorizer(
                allowed_domains=settings.active_scan_allowed_domains,
                allowed_cidrs=settings.active_scan_allowed_cidrs,
            ),
        )
        self.proxy_client = ProxyCoreClient(
            settings.proxy_core_management_url,
            token=settings.proxy_core_management_token,
        )
        self.regional_catalog = RegionalSourceCatalog.from_directory(
            settings.regional_source_catalog_dir
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    state = ApiState(settings)
    bearer = HTTPBearer(auto_error=False)
    authenticator = TokenAuthenticator(
        legacy_admin_token=settings.api_token,
        token_spec=settings.api_tokens,
    )

    def require_scope(required_scope: str):
        async def dependency(
            credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
        ) -> str:
            if not authenticator.is_enabled():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="api_auth_not_configured",
                )
            if credentials is None or credentials.scheme.lower() != "bearer":
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Missing bearer token.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            principal = authenticator.resolve(credentials.credentials)
            if principal is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid bearer token.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if not principal.has_scope(required_scope):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Insufficient token scope.",
                )
            return principal.token_id

        return dependency

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await state.broker.connect()
        try:
            yield
        finally:
            await state.broker.close()

    app = FastAPI(
        title="Scraper Orchestration Layer",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        try:
            await state.broker.stream_length(settings.redis_task_stream)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="redis_unavailable",
            ) from exc
        return {"ok": True}

    @app.get("/readyz")
    async def readyz() -> dict[str, object]:
        try:
            readiness = await state.proxy_client.readiness()
        except Exception as exc:
            PROXY_CORE_READY.set(0)
            return {"ok": False, "proxy_core": {"error": "proxy_core_unavailable"}}
        PROXY_CORE_READY.set(1 if readiness.ok else 0)
        PROXY_CORE_CONNECT_CAPABLE.set(readiness.connect_capable)
        ok = (
            readiness.ok
            and readiness.active >= settings.min_proxy_active
            and readiness.connect_capable >= settings.min_proxy_connect_capable
            and (
                readiness.success_rate is None
                or readiness.success_rate >= settings.min_proxy_success_rate
            )
        )
        return {
            "ok": ok,
            "proxy_core": readiness.model_dump(mode="json", exclude={"raw"}),
        }

    @app.post(
        "/tasks",
        response_model=EnqueueResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def enqueue_task(
        task: ScrapeTask,
        actor: str = Depends(require_scope("tasks:write")),
    ) -> EnqueueResponse:
        with task_span(
            "api.enqueue_task",
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            domain=task.domain,
        ):
            return await _enqueue_task(task, actor)

    async def _reject_task(
        task: ScrapeTask,
        actor: str,
        *,
        reason: str,
        status_code: int,
        metadata: dict[str, object] | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        audit_metadata: dict[str, object] = {
            "parser_type": task.parser_type,
            "domain": task.domain,
        }
        if metadata:
            audit_metadata.update(metadata)
        await state.broker.publish_audit_event(
            AuditEvent(
                action="task.enqueue",
                actor=actor,
                tenant_id=task.tenant_id,
                resource_type="task",
                resource_id=task.task_id,
                outcome="rejected",
                reason=reason,
                metadata=audit_metadata,
            )
        )
        headers = {}
        if retry_after_seconds is not None:
            headers["Retry-After"] = str(retry_after_seconds)
        raise HTTPException(
            status_code=status_code,
            detail=reason,
            headers=headers,
        )

    async def _enqueue_task(task: ScrapeTask, actor: str) -> EnqueueResponse:
        task = task.model_copy(update={"max_attempts": settings.task_max_attempts})

        if task.parser_type not in PARSER_REGISTRY:
            await _reject_task(
                task,
                actor,
                reason="unknown_parser_type",
                status_code=422,
                metadata={"known_parser_types": sorted(PARSER_REGISTRY)},
            )

        if task.parser_type == "regional_source":
            source_id = task.payload.get("source_id")
            if not isinstance(source_id, str) or not source_id:
                await _reject_task(
                    task,
                    actor,
                    reason="regional_source_id_required",
                    status_code=422,
                )
            try:
                profile = state.regional_catalog.active(source_id)
                profile.verify_task_target(task)
                profile.validated_query(task)
            except ValueError as exc:
                await _reject_task(
                    task,
                    actor,
                    reason="regional_source_profile_rejected",
                    status_code=422,
                    metadata={"source_id": source_id, "profile_error": str(exc)},
                )

        if task.proxy_mode == ProxyMode.STICKY:
            if not settings.proxy_session_integration_enabled:
                await _reject_task(
                    task,
                    actor,
                    reason="sticky_proxy_sessions_disabled",
                    status_code=422,
                )
            if task.proxy_session_id is None:
                task = task.model_copy(update={"proxy_session_id": f"session_{uuid4().hex}"})

        task = enrich_task_with_default_proxy(
            task,
            http_proxy_url=settings.tool_http_proxy_url,
            socks_proxy_url=settings.tool_socks_proxy_url,
        )

        authorization = state.admission.authorize(task)
        if not authorization.allowed:
            await _reject_task(
                task,
                actor,
                reason=authorization.reason or "active_scan_target_not_authorized",
                status_code=authorization.status_code or status.HTTP_403_FORBIDDEN,
            )

        proxy_error = task_proxy_validation_error(
            task,
            http_proxy_url=settings.tool_http_proxy_url,
            socks_proxy_url=settings.tool_socks_proxy_url,
            additional_proxy_urls=settings.tool_additional_allowed_proxy_urls,
        )
        if proxy_error:
            await _reject_task(
                task,
                actor,
                reason=proxy_error,
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        task_stream_length = await total_task_stream_length() + await state.broker.frontier_length()
        guard_scope = task_guard_scope(task)
        domain_pending_count = await state.broker.scope_backlog_count(guard_scope)
        decision = state.admission.decide(
            task=task,
            snapshot=AdmissionSnapshot(
                task_stream_length=task_stream_length,
                domain_pending_count=domain_pending_count,
            ),
        )
        if not decision.allowed:
            await _reject_task(
                task,
                actor,
                reason=decision.reason or "admission_rejected",
                status_code=decision.status_code or status.HTTP_429_TOO_MANY_REQUESTS,
                retry_after_seconds=decision.retry_after_seconds,
                metadata={
                    "task_stream_length": task_stream_length,
                    "domain_pending_count": domain_pending_count,
                },
            )
        if settings.scheduler_enabled:
            message_id = await state.broker.enqueue_frontier_task(
                task,
                dedupe_ttl_seconds=settings.task_dedupe_ttl_seconds,
            )
        else:
            message_id = await state.broker.enqueue_task(
                task,
                dedupe_ttl_seconds=settings.task_dedupe_ttl_seconds,
            )
        if message_id is None:
            TASKS_DEDUPED.labels(task.parser_type).inc()
        await state.broker.publish_audit_event(
            AuditEvent(
                action="task.enqueue",
                actor=actor,
                tenant_id=task.tenant_id,
                resource_type="task",
                resource_id=task.task_id,
                outcome="duplicate" if message_id is None else "accepted",
                metadata={
                    "parser_type": task.parser_type,
                    "domain": task.domain,
                    "guard_scope": guard_scope,
                    "stream_message_id": message_id,
                },
            )
        )
        return EnqueueResponse(
            task_id=task.task_id,
            stream_message_id=message_id,
            duplicate=message_id is None,
            proxy_session_id=task.proxy_session_id,
        )

    async def collect_stream_overview() -> StreamOverview:
        task_len = await total_task_stream_length()
        failed_len = await state.broker.stream_length(settings.redis_failed_stream)
        dlq_len = await state.broker.stream_length(settings.redis_dlq_stream)
        malformed_len = await state.broker.stream_length(settings.redis_malformed_stream)
        expired_len = await state.broker.stream_length(settings.redis_expired_stream)
        challenge_len = await state.broker.stream_length(
            settings.redis_access_challenge_stream
        )
        frontier_len = await state.broker.frontier_length()
        REDIS_STREAM_LENGTH.labels(f"{settings.redis_task_stream}:all").set(task_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_failed_stream).set(failed_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_dlq_stream).set(dlq_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_malformed_stream).set(malformed_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_expired_stream).set(expired_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_access_challenge_stream).set(challenge_len)
        REDIS_STREAM_LENGTH.labels(settings.redis_frontier_zset).set(frontier_len)
        return StreamOverview(
            task_stream=task_len,
            frontier=frontier_len,
            failed_stream=failed_len,
            dlq_stream=dlq_len,
            malformed_stream=malformed_len,
            expired_stream=expired_len,
            access_challenge_stream=challenge_len,
        )

    async def total_task_stream_length() -> int:
        total = 0
        for parser_type in PARSER_REGISTRY:
            stream = RedisStreamsBroker.parser_task_stream(
                settings.redis_task_stream,
                parser_type,
            )
            length = await state.broker.stream_length(stream)
            REDIS_STREAM_LENGTH.labels(stream).set(length)
            total += length
        return total

    @app.get("/streams", response_model=StreamOverview)
    async def streams(
        _: str = Depends(require_scope("streams:read")),
    ) -> StreamOverview:
        return await collect_stream_overview()

    @app.get(
        "/workers",
        response_model=list[WorkerHeartbeat],
    )
    async def workers(
        _: str = Depends(require_scope("workers:read")),
    ) -> list[WorkerHeartbeat]:
        return await state.broker.list_worker_heartbeats()

    @app.get("/dlq", response_model=list[DlqEntry])
    async def dlq(
        count: int = 50,
        _: str = Depends(require_scope("dlq:read")),
    ) -> list[DlqEntry]:
        entries = await state.broker.read_dlq(count=max(1, min(count, 500)))
        return [
            DlqEntry(stream_message_id=entry.stream_message_id, failure=entry.failure)
            for entry in entries
        ]

    @app.post(
        "/dlq/{message_id}/requeue",
        response_model=RequeueResponse,
    )
    async def requeue_dlq(
        message_id: str,
        reset_attempt: bool = True,
        actor: str = Depends(require_scope("dlq:requeue")),
    ) -> RequeueResponse:
        with task_span("api.dlq_requeue", dlq_message_id=message_id, actor=actor):
            return await _requeue_dlq(message_id, reset_attempt, actor)

    async def _requeue_dlq(
        message_id: str,
        reset_attempt: bool,
        actor: str,
    ) -> RequeueResponse:
        new_message_id = await state.broker.requeue_dlq_message(
            message_id=message_id,
            reset_attempt=reset_attempt,
        )
        if new_message_id is None:
            await state.broker.publish_audit_event(
                AuditEvent(
                    action="dlq.requeue",
                    actor=actor,
                    resource_type="dlq_message",
                    resource_id=message_id,
                    outcome="not_found",
                )
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="DLQ message not found.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="dlq.requeue",
                actor=actor,
                resource_type="dlq_message",
                resource_id=message_id,
                outcome="accepted",
                metadata={"new_stream_message_id": new_message_id},
            )
        )
        return RequeueResponse(
            source_stream_message_id=message_id,
            new_stream_message_id=new_message_id,
        )

    @app.get(
        "/access-challenges",
        response_model=list[AccessChallengeEntry],
    )
    async def access_challenges(
        count: int = 50,
        _: str = Depends(require_scope("challenges:read")),
    ) -> list[AccessChallengeEntry]:
        entries = await state.broker.read_access_challenges(
            count=max(1, min(count, 500))
        )
        return [
            AccessChallengeEntry(
                stream_message_id=entry.stream_message_id,
                challenge=entry.challenge,
            )
            for entry in entries
        ]

    @app.post(
        "/access-challenges/{message_id}/approval-requests",
        response_model=OperatorApprovalRequest,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_approval_request(
        message_id: str,
        request: ApprovalRequestCreateInput,
        actor: str = Depends(require_scope("challenges:request-approval")),
    ) -> OperatorApprovalRequest:
        if state.approval_signer is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="approval_signing_not_configured",
            )
        if request.lease_ttl_seconds > settings.approval_lease_max_ttl_seconds:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="approval_lease_ttl_exceeds_policy",
            )
        challenge = await state.broker.get_access_challenge(message_id)
        if challenge is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Access challenge not found.",
            )
        now = datetime.now(UTC)
        expires_at = min(
            challenge.expires_at,
            now + timedelta(seconds=settings.approval_request_ttl_seconds),
        )
        if expires_at <= now:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Access challenge expired.",
            )
        approval_request = OperatorApprovalRequest(
            challenge_message_id=message_id,
            task_id=challenge.task.task_id,
            tenant_id=challenge.task.tenant_id,
            capability=ApprovalCapability.CHALLENGE_RESUME,
            target_scope=task_guard_scope(challenge.task),
            task_digest=approval_task_digest(challenge.task),
            purpose=request.purpose,
            requested_by=actor,
            requested_lease_ttl_seconds=request.lease_ttl_seconds,
            requested_at=now,
            expires_at=expires_at,
        )
        if not await state.broker.store_approval_request(approval_request):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request already exists.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="approval.request",
                actor=actor,
                tenant_id=challenge.task.tenant_id,
                resource_type="approval_request",
                resource_id=approval_request.request_id,
                outcome="accepted",
                metadata={
                    "challenge_message_id": message_id,
                    "capability": approval_request.capability.value,
                    "target_scope": approval_request.target_scope,
                    "task_digest": approval_request.task_digest,
                    "expires_at": approval_request.expires_at.isoformat(),
                },
            )
        )
        return approval_request

    @app.get(
        "/approval-requests/{request_id}",
        response_model=OperatorApprovalRequest,
    )
    async def get_approval_request(
        request_id: str,
        _: str = Depends(require_scope("approvals:read")),
    ) -> OperatorApprovalRequest:
        approval_request = await state.broker.get_approval_request(request_id)
        if approval_request is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval request not found.",
            )
        return approval_request

    @app.post(
        "/approval-requests/{request_id}/approve",
        response_model=ApprovalLease,
    )
    async def approve_request(
        request_id: str,
        request: ApprovalDecisionInput,
        actor: str = Depends(require_scope("approvals:approve")),
    ) -> ApprovalLease:
        assert request.approved is True
        if state.approval_signer is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="approval_signing_not_configured",
            )
        pending = await state.broker.get_approval_request(request_id)
        if pending is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval request not found.",
            )
        now = datetime.now(UTC)
        if pending.state != ApprovalRequestState.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request is not pending.",
            )
        if pending.expires_at <= now:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Approval request expired.",
            )
        if pending.requested_by == actor:
            await state.broker.publish_audit_event(
                AuditEvent(
                    action="approval.grant",
                    actor=actor,
                    tenant_id=pending.tenant_id,
                    resource_type="approval_request",
                    resource_id=pending.request_id,
                    outcome="rejected",
                    reason="approval_self_approval_forbidden",
                )
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="approval_self_approval_forbidden",
            )
        challenge = await state.broker.get_access_challenge(
            pending.challenge_message_id
        )
        if challenge is None:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Access challenge expired or disappeared.",
            )
        if (
            challenge.task.task_id != pending.task_id
            or challenge.task.tenant_id != pending.tenant_id
            or task_guard_scope(challenge.task) != pending.target_scope
            or approval_task_digest(challenge.task) != pending.task_digest
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Parked challenge no longer matches the approval request.",
            )
        lease_expires_at = min(
            challenge.expires_at,
            now
            + timedelta(
                seconds=min(
                    pending.requested_lease_ttl_seconds,
                    settings.approval_lease_max_ttl_seconds,
                )
            ),
        )
        unsigned_lease = ApprovalLease(
            request_id=pending.request_id,
            challenge_message_id=pending.challenge_message_id,
            task_id=pending.task_id,
            tenant_id=pending.tenant_id,
            capability=pending.capability,
            target_scope=pending.target_scope,
            task_digest=pending.task_digest,
            purpose=pending.purpose,
            approved_by=actor,
            issued_at=now,
            expires_at=lease_expires_at,
            signature="0" * 64,
        )
        lease = state.approval_signer.sign(unsigned_lease)
        approved = OperatorApprovalRequest.model_validate(
            {
                **pending.model_dump(mode="python"),
                "state": ApprovalRequestState.APPROVED,
                "approved_by": actor,
                "approved_at": now,
                "approval_id": lease.approval_id,
            }
        )
        if not await state.broker.activate_approval_request(
            pending=pending,
            approved=approved,
            lease=lease,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request was already decided.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="approval.grant",
                actor=actor,
                tenant_id=lease.tenant_id,
                resource_type="approval_lease",
                resource_id=lease.approval_id,
                outcome="accepted",
                metadata={
                    "request_id": lease.request_id,
                    "challenge_message_id": lease.challenge_message_id,
                    "capability": lease.capability.value,
                    "target_scope": lease.target_scope,
                    "task_digest": lease.task_digest,
                    "expires_at": lease.expires_at.isoformat(),
                },
            )
        )
        return lease

    @app.post(
        "/approval-requests/{request_id}/deny",
        response_model=OperatorApprovalRequest,
    )
    async def deny_request(
        request_id: str,
        request: ApprovalDenialInput,
        actor: str = Depends(require_scope("approvals:deny")),
    ) -> OperatorApprovalRequest:
        pending = await state.broker.get_approval_request(request_id)
        if pending is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval request not found.",
            )
        now = datetime.now(UTC)
        if pending.state != ApprovalRequestState.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request is not pending.",
            )
        if pending.expires_at <= now:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Approval request expired.",
            )
        denied = OperatorApprovalRequest.model_validate(
            {
                **pending.model_dump(mode="python"),
                "state": ApprovalRequestState.DENIED,
                "denied_by": actor,
                "denied_at": now,
                "denial_reason": request.reason,
            }
        )
        if not await state.broker.deny_approval_request(
            pending=pending,
            denied=denied,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request was already decided.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="approval.deny",
                actor=actor,
                tenant_id=denied.tenant_id,
                resource_type="approval_request",
                resource_id=denied.request_id,
                outcome="accepted",
                reason=request.reason,
                metadata={
                    "challenge_message_id": denied.challenge_message_id,
                    "capability": denied.capability.value,
                    "target_scope": denied.target_scope,
                    "task_digest": denied.task_digest,
                },
            )
        )
        return denied

    @app.get(
        "/approval-leases/{approval_id}",
        response_model=ApprovalLease,
    )
    async def get_approval_lease(
        approval_id: str,
        _: str = Depends(require_scope("approvals:read")),
    ) -> ApprovalLease:
        try:
            lease = await state.broker.get_approval_lease(approval_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval lease integrity check failed.",
            ) from exc
        if lease is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval lease not found.",
            )
        return lease

    @app.post(
        "/approval-leases/{approval_id}/revoke",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def revoke_approval_lease(
        approval_id: str,
        request: ApprovalRevocationInput,
        actor: str = Depends(require_scope("approvals:revoke")),
    ) -> Response:
        try:
            revoked = await state.broker.revoke_approval_lease(
                approval_id=approval_id,
                actor=actor,
                reason=request.reason,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval lease cannot be revoked.",
            ) from exc
        if not revoked:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval lease not found.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="approval.revoke",
                actor=actor,
                resource_type="approval_lease",
                resource_id=approval_id,
                outcome="accepted",
                reason=request.reason,
            )
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get(
        "/regional-sources",
        response_model=list[RegionalSourceSummary],
    )
    async def regional_sources(
        country_code: str | None = None,
        active_only: bool = False,
        _: str = Depends(require_scope("sources:read")),
    ) -> list[RegionalSourceSummary]:
        country = country_code.upper() if country_code else None
        profiles = [
            profile
            for profile in state.regional_catalog.profiles()
            if (country is None or profile.country_code == country)
            and (not active_only or profile.run_state.value == "active")
        ]
        return [
            RegionalSourceSummary(
                source_id=profile.source_id,
                country_code=profile.country_code,
                title=profile.title,
                run_state=profile.run_state.value,
                access=profile.access.value,
                transport=profile.transport.value,
                endpoint_url=(str(profile.endpoint_url) if profile.endpoint_url else None),
                profile_revision=profile.profile_revision,
                verified_at=profile.verified_at.isoformat(),
                source_schema=profile.source_schema,
            )
            for profile in profiles
        ]

    @app.post(
        "/access-challenges/{message_id}/resume",
        response_model=RequeueResponse,
    )
    async def resume_access_challenge(
        message_id: str,
        request: AccessChallengeResumeRequest,
        actor: str = Depends(require_scope("challenges:resume")),
    ) -> RequeueResponse:
        if state.approval_signer is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="approval_signing_not_configured",
            )
        try:
            lease = await state.broker.get_approval_lease(request.approval_id)
            if lease is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Approval lease not found.",
                )
            if lease.state != ApprovalLeaseState.ACTIVE:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Approval lease is not active.",
                )
            if lease.expires_at <= datetime.now(UTC):
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Approval lease expired.",
                )
            new_message_id = await state.broker.resume_access_challenge_with_approval(
                message_id=message_id,
                lease=lease,
                reset_attempt=True,
            )
        except HTTPException:
            raise
        except ValueError as exc:
            await state.broker.publish_audit_event(
                AuditEvent(
                    action="access_challenge.resume",
                    actor=actor,
                    resource_type="access_challenge",
                    resource_id=message_id,
                    outcome="rejected",
                    reason=str(exc),
                    metadata={"approval_id": request.approval_id},
                )
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval lease does not authorize this resume.",
            ) from exc
        if new_message_id is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Access challenge not found.",
            )
        await state.broker.publish_audit_event(
            AuditEvent(
                action="access_challenge.resume",
                actor=actor,
                resource_type="access_challenge",
                resource_id=message_id,
                outcome="accepted",
                metadata={
                    "approval_id": request.approval_id,
                    "new_stream_message_id": new_message_id,
                },
            )
        )
        return RequeueResponse(
            source_stream_message_id=message_id,
            new_stream_message_id=new_message_id,
        )

    @app.get("/metrics")
    async def metrics() -> Response:
        await collect_stream_overview()
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
